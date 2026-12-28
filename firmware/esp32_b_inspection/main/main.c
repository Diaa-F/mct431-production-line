/*
 * ESP32 B - Inspection Station (Milestone 1)
 *
 * Connects over Wi-Fi and establishes a TCP socket link with the Gateway.
 * Receives inspection jobs with length-prefixed framing:
 *     [length: 2B (big-endian)] [type: 1B] [payload: (length - 1) B]
 *
 * Implements the 3 distinct event model:
 *   1. Transport Delivery
 *   2. Immediate Application Acceptance (MSG_JOB_ACCEPTED)
 *   3. Explicit Work Completion after configurable delay (MSG_JOB_RESULT)
 *
 * Deterministic Inspection Rule:
 *   REJECT (FAIL) if (part_id + K) % N == 0, else ACCEPT (PASS).
 *   Parameters N, K, and inspection delay are assigned at runtime by the Gateway.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "lwip/tcp.h"

#include "lwip/err.h"
#include "lwip/sockets.h"
#include "lwip/sys.h"
#include <lwip/netdb.h>

#include "config_local.h"
#include <stdatomic.h>
#if __has_include("discussion_local.h")
#include "discussion_local.h"
#endif
#include "esp_timer.h"
#include "protocol_b.h"
#include "bench.h"

static const char *TAG = "ESP32_B_INSPECT";

#define WIFI_CONNECTED_BIT BIT0
#define WIFI_FAIL_BIT      BIT1
static EventGroupHandle_t s_wifi_event_group;
static esp_timer_handle_t reconnect_timer;
static atomic_bool phone;
static atomic_uint failures;
static atomic_bool use_fallback;

static void profile(bool alternate) {
    wifi_config_t station = {
        .sta = { .ssid = WIFI_SSID, .password = WIFI_PASS,
            .scan_method = WIFI_ALL_CHANNEL_SCAN,
            .sort_method = WIFI_CONNECT_AP_BY_SIGNAL,
            .threshold.authmode = WIFI_AUTH_WPA2_PSK }
    };
#ifdef DISCUSSION_SSID
    if (alternate) {
        strlcpy((char*)station.sta.ssid,DISCUSSION_SSID,sizeof station.sta.ssid);
        strlcpy((char*)station.sta.password,DISCUSSION_PASS,sizeof station.sta.password);
    }
#endif
    phone=alternate;
    failures=0;
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA,&station));
    ESP_LOGI(TAG,"Selected %s profile",alternate?"discussion":"laptop");
}

static void retry_wifi(void *arg) {
    if (phone && (use_fallback || failures>=2)) profile(false);
    esp_wifi_connect();
}

/* A local advertisement is only an address hint. Authentication still requires
   the original gateway CA, server name and client certificate. */
static void gateway_address(char host[16]) {
    strlcpy(host,GATEWAY_IP,16);
#ifdef DISCUSSION_SSID
    if (!phone) return;
    strlcpy(host,DISCUSSION_HOST,16);
    int fd=socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    if (fd<0) return;
    struct sockaddr_in local={.sin_family=AF_INET,.sin_port=htons(43150)},from={0};
    struct timeval timeout={.tv_sec=1,.tv_usec=300000};
    setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof timeout);
    if (!bind(fd,(struct sockaddr*)&local,sizeof local)) {
        char buf[32];
        socklen_t len=sizeof from;
        int n=recvfrom(fd,buf,sizeof buf,0,(struct sockaddr*)&from,&len);
        uint32_t ip=ntohl(from.sin_addr.s_addr);
        if(n==sizeof("MCT431 gateway 1")-1 && !memcmp(buf,"MCT431 gateway 1",n) &&
           (ip&0xfffffff0U)==0xac140a00U && ip>0xac140a01U && ip<0xac140a0fU)
            inet_ntop(AF_INET,&from.sin_addr,host,16);
    }
    close(fd);
#endif
}

/* Rule configuration parameters (configurable at runtime) */
static uint16_t s_rule_N = 3;
static uint16_t s_rule_K = 0;
static uint16_t s_insp_delay_ms = 300;

/* Statistics & bounded deduplication */
static uint32_t s_inspected_count = 0;
#define JOB_CACHE_SIZE 16
typedef struct {
    bool valid;
    uint32_t job_id;
    uint32_t part_id;
    uint8_t verdict;
} cached_job_t;
static cached_job_t s_job_cache[JOB_CACHE_SIZE];
static size_t s_job_cache_pos = 0;

static bool s_have_rule_cmd = false;
static uint32_t s_last_rule_cmd_id = 0;
static uint16_t s_last_rule_N = 0;
static uint16_t s_last_rule_K = 0;
static uint16_t s_last_rule_delay_ms = 0;

/* Socket handle */
static int s_sock = -1;
static SemaphoreHandle_t s_sock_mutex = NULL;

static cached_job_t *find_cached_job(uint32_t job_id)
{
    for (size_t i = 0; i < JOB_CACHE_SIZE; i++) {
        if (s_job_cache[i].valid && s_job_cache[i].job_id == job_id) {
            return &s_job_cache[i];
        }
    }
    return NULL;
}

static void cache_job(uint32_t job_id, uint32_t part_id, uint8_t verdict)
{
    s_job_cache[s_job_cache_pos] = (cached_job_t) {
        .valid = true,
        .job_id = job_id,
        .part_id = part_id,
        .verdict = verdict,
    };
    s_job_cache_pos = (s_job_cache_pos + 1) % JOB_CACHE_SIZE;
}

#include "esp_tls.h"
#include "esp_ota_ops.h"
#include "esp_sleep.h"
#include "esp_app_desc.h"
#include "driver/gpio.h"
#include <stdatomic.h>
static esp_tls_t *channel;
static atomic_bool ready, idle, sensor_bad;
static unsigned wifi_wait = 2;
static int64_t last_work, simulated_until;
static bool benchmarking;
static atomic_bool radio_started;
static bool timer_wake;
// Never suspend a live session. Only the TCP owner may enter deep sleep.
#define OFFLINE_LIMIT_US 90000000LL
#define RETRY_SLEEP_US 15000000ULL
static esp_ota_handle_t update;
static const esp_partition_t *slot;
static uint32_t remaining;
static int64_t update_deadline;
extern const unsigned char ca[] asm("_binary_ca_local_pem_start");
extern const unsigned char cert[] asm("_binary_cert_local_pem_start");
extern const unsigned char key[] asm("_binary_key_local_pem_start");

static void abort_update(void) {
    if (update) esp_ota_abort(update);
    update = 0;
    remaining = 0;
}

static bool open_channel(const char *host) {
    esp_tls_cfg_t cfg = {
        .cacert_buf=ca, .cacert_bytes=strlen((const char*)ca)+1,
        .clientcert_buf=cert, .clientcert_bytes=strlen((const char*)cert)+1,
        .clientkey_buf=key, .clientkey_bytes=strlen((const char*)key)+1,
        .common_name="gateway.mct431", .timeout_ms=5000
    };
    channel = esp_tls_init();
    if (!channel) return false;
    if (esp_tls_conn_new_sync(host, strlen(host), GATEWAY_PORT, &cfg, channel)!=1 ||
        esp_tls_get_conn_sockfd(channel, &s_sock)!=ESP_OK) {
        esp_tls_conn_destroy(channel);
        channel=NULL;
        return false;
    }
    return true;
}
static int recv_exact(int sock, void *buffer, size_t length)
{
    uint8_t *out = (uint8_t *)buffer;
    size_t received = 0;
    while (received < length) {
        xSemaphoreTake(s_sock_mutex,portMAX_DELAY);
        int pending = esp_tls_get_bytes_avail(channel);
        xSemaphoreGive(s_sock_mutex);
        if (pending<=0) {
            fd_set fds;
            FD_ZERO(&fds);
            FD_SET(sock,&fds);
            struct timeval tv={.tv_sec=5};
            int rc=select(sock+1,&fds,NULL,NULL,&tv);
            if (!rc && !received && length==2) continue;
            if (rc<=0) return -1;
        }
        xSemaphoreTake(s_sock_mutex,portMAX_DELAY);
        int n = esp_tls_conn_read(channel, out + received, length - received);
        xSemaphoreGive(s_sock_mutex);
        if (n <= 0) return n;
        received += (size_t)n;
    }
    return (int)received;
}

static void wifi_event_handler(void* arg, esp_event_base_t event_base,
                               int32_t event_id, void* event_data)
{
    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_event_group, WIFI_CONNECTED_BIT);
        wifi_event_sta_disconnected_t *disconn = (wifi_event_sta_disconnected_t *)event_data;
        if (phone) failures++;
        uint8_t reason = disconn ? disconn->reason : 0;
        {
            if (s_sock >= 0) shutdown(s_sock, SHUT_RDWR);
            esp_timer_start_once(reconnect_timer, wifi_wait*1000000ULL);
            if (wifi_wait<16) wifi_wait*=2;
            ESP_LOGW(TAG, "Retrying Wi-Fi... reason=%u %s", reason,
                     (reason == 201) ? "(NO_AP_FOUND: SSID not in air or 5GHz only)" :
                     (reason == 202 || reason == 15) ? "(AUTH_FAIL: Password mismatch)" : "");
        }
    } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t* event = (ip_event_got_ip_t*) event_data;
        ESP_LOGI(TAG, "Wi-Fi Connected! IP: " IPSTR, IP2STR(&event->ip_info.ip));
        failures=0;
        wifi_wait=2;
        esp_timer_stop(reconnect_timer);
        xEventGroupSetBits(s_wifi_event_group, WIFI_CONNECTED_BIT);
    }
}

static void wifi_init_sta(void)
{
    s_wifi_event_group = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    esp_event_handler_instance_t instance_any_id;
    esp_event_handler_instance_t instance_got_ip;
    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT,
                                                        ESP_EVENT_ANY_ID,
                                                        &wifi_event_handler,
                                                        NULL,
                                                        &instance_any_id));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT,
                                                        IP_EVENT_STA_GOT_IP,
                                                        &wifi_event_handler,
                                                        NULL,
                                                        &instance_got_ip));

    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
#ifdef DISCUSSION_SSID
    profile(true);
#else
    profile(false);
#endif
    ESP_ERROR_CHECK(esp_wifi_start());
    radio_started=true;

    ESP_LOGI(TAG, "Connecting to configured hotspot");
}

static bool send_tcp_msg(uint8_t type, const uint8_t *payload, uint16_t payload_len)
{
    if (!ready) return false;

    uint16_t total_len = 1 + payload_len; /* type (1B) + payload */
    uint8_t buf[512];
    if (total_len + 2 > sizeof(buf)) return false;

    /* Length-prefix: 2 bytes big-endian */
    buf[0] = (uint8_t)((total_len >> 8) & 0xFF);
    buf[1] = (uint8_t)(total_len & 0xFF);
    buf[2] = type;
    if (payload_len > 0 && payload != NULL) {
        memcpy(&buf[3], payload, payload_len);
    }

    if (xSemaphoreTake(s_sock_mutex, pdMS_TO_TICKS(500)) == pdTRUE) {
        size_t sent = 0;
        size_t wire_len = (size_t)total_len + 2;
        while (ready && sent < wire_len) {
            int written = esp_tls_conn_write(channel, buf + sent, wire_len - sent);
            if (written <= 0) { shutdown(s_sock,SHUT_RDWR); break; }
            sent += (size_t)written;
        }
        xSemaphoreGive(s_sock_mutex);
        return sent == wire_len;
    }
    return false;
}

static void send_job_accepted(uint32_t job_id, uint32_t part_id, uint8_t status)
{
    uint8_t payload[9];
    payload[0] = (uint8_t)((job_id >> 24) & 0xFF);
    payload[1] = (uint8_t)((job_id >> 16) & 0xFF);
    payload[2] = (uint8_t)((job_id >> 8) & 0xFF);
    payload[3] = (uint8_t)(job_id & 0xFF);

    payload[4] = (uint8_t)((part_id >> 24) & 0xFF);
    payload[5] = (uint8_t)((part_id >> 16) & 0xFF);
    payload[6] = (uint8_t)((part_id >> 8) & 0xFF);
    payload[7] = (uint8_t)(part_id & 0xFF);

    payload[8] = status;
    send_tcp_msg(MSG_JOB_ACCEPTED, payload, sizeof(payload));
}

static void send_job_result(uint32_t job_id, uint32_t part_id, uint8_t verdict)
{
    uint8_t payload[9];
    payload[0] = (uint8_t)((job_id >> 24) & 0xFF);
    payload[1] = (uint8_t)((job_id >> 16) & 0xFF);
    payload[2] = (uint8_t)((job_id >> 8) & 0xFF);
    payload[3] = (uint8_t)(job_id & 0xFF);

    payload[4] = (uint8_t)((part_id >> 24) & 0xFF);
    payload[5] = (uint8_t)((part_id >> 16) & 0xFF);
    payload[6] = (uint8_t)((part_id >> 8) & 0xFF);
    payload[7] = (uint8_t)(part_id & 0xFF);

    payload[8] = verdict;
    send_tcp_msg(MSG_JOB_RESULT, payload, sizeof(payload));
}

static SemaphoreHandle_t work_lock;
static uint32_t session, highest, active_id, active_part;
static int64_t finish_us;
/* One job can be outstanding. Commit its verdict before reporting it. */
static nvs_handle_t store_handle;
static struct {
    uint32_t token, command, id, part;
    uint16_t n, k, delay;
    uint8_t verdict, done;
} journal;

static void checkpoint(uint8_t done, uint8_t verdict)
{
    journal.token = session;
    journal.command = s_last_rule_cmd_id;
    journal.id = active_id;
    journal.part = active_part;
    journal.n = s_rule_N;
    journal.k = s_rule_K;
    journal.delay = s_insp_delay_ms;
    journal.verdict = verdict;
    journal.done = done;
    ESP_ERROR_CHECK(nvs_set_blob(store_handle, "last", &journal, sizeof(journal)));
    ESP_ERROR_CHECK(nvs_commit(store_handle));
}

static uint32_t read32(const uint8_t *p)
{
    return ((uint32_t)p[0]<<24) | ((uint32_t)p[1]<<16) | ((uint32_t)p[2]<<8) | p[3];
}

static void inspection_task(void *unused)
{
    for (;;) {
        xSemaphoreTake(work_lock, portMAX_DELAY);
        int64_t now=esp_timer_get_time();
        bool bad=!gpio_get_level(GPIO_NUM_27) || now<simulated_until;
        if (bad!=sensor_bad) {
            sensor_bad=bad;
            if (active_id) finish_us=now+1000LL*s_insp_delay_ms;
            uint8_t flag=bad;
            send_tcp_msg(0x66,&flag,1);
        }
        if (update && now>update_deadline) abort_update();
        idle=!update && !benchmarking && (bad || !ready || (!active_id && now-last_work>=30000000));
        static int requested=-1;
        int mode=idle ? WIFI_PS_MIN_MODEM : WIFI_PS_NONE;
        if (radio_started && requested!=mode && esp_wifi_set_ps((wifi_ps_type_t)mode)==ESP_OK) {
            requested=mode;
            ESP_LOGI(TAG,"Power policy %s", idle ? "MIN_MODEM" : "NONE");
        }
        if (active_id && !bad && ready && now >= finish_us) {
            uint8_t verdict = ((active_part + s_rule_K) % s_rule_N == 0)
                              ? VERDICT_FAIL : VERDICT_PASS;
            checkpoint(1, verdict);
            s_inspected_count++;
            cache_job(active_id, active_part, verdict);
            send_job_result(active_id, active_part, verdict);
            active_id = 0;
        }
        xSemaphoreGive(work_lock);
        vTaskDelay(idle ? pdMS_TO_TICKS(100) : 1);
    }
}

/* OTA packets arrive only on the authenticated maintenance connection. */
static void maintenance(uint8_t type, const uint8_t *p, uint16_t len) {
    uint8_t result=1;
    if (type==0x60 && len==4 && !active_id && !update && !sensor_bad) {
        uint32_t size=read32(p);
        slot=esp_ota_get_next_update_partition(NULL);
        if (slot && size && size<=slot->size &&
            esp_ota_begin(slot, OTA_WITH_SEQUENTIAL_WRITES, &update)==ESP_OK) {
            remaining=size;
            result=0;
        }
    } else if (type==0x61 && update && len && len<=remaining) {
        if (esp_ota_write(update,p,len)==ESP_OK) {
            remaining-=len;
            result=0;
        }
    } else if (type==0x62 && update && !len && !remaining) {
        esp_app_desc_t desc;
        esp_err_t status=esp_ota_end(update);
        update=0;
        if (status==ESP_OK && esp_ota_get_partition_description(slot,&desc)==ESP_OK &&
            !strncmp(desc.project_name,esp_app_get_description()->project_name,sizeof(desc.project_name)) &&
            esp_ota_set_boot_partition(slot)==ESP_OK) result=0;
    }
    if (result) abort_update();
    update_deadline=esp_timer_get_time()+15000000;
    send_tcp_msg(0x63,&result,1);
    if (!result && type==0x62) {
        vTaskDelay(pdMS_TO_TICKS(200));
        esp_restart();
    }
}
static void process_message(uint8_t type, const uint8_t *payload, uint16_t len)
{
    last_work=esp_timer_get_time();
    if (type>=0x60 && type<=0x62) { maintenance(type,payload,len); return; }
    if (update) return;
    if (type==0x65 && len==1 && payload[0]<=60) {
        simulated_until=last_work+1000000LL*payload[0];
        return;
    }
    if (sensor_bad) return;
    switch (type) {
    case 0x30:
        if ((len == 2 || len == 3) && !active_id) {
            benchmarking=payload[0] || payload[1];
            bench_select(((uint16_t)payload[0]<<8)|payload[1]);
            bench_mqtt(len==3 && payload[2]==1);
            s_have_rule_cmd = false;
            send_tcp_msg(0x31,payload,2);
        }
        break;
    case MSG_RULE_CONFIG:
        if (len == 14) {
            uint32_t token = read32(payload+10);
            uint32_t cmd_id = ((uint32_t)payload[0] << 24) | ((uint32_t)payload[1] << 16) |
                              ((uint32_t)payload[2] << 8)  | ((uint32_t)payload[3]);
            uint16_t new_N = ((uint16_t)payload[4] << 8) | (uint16_t)payload[5];
            uint16_t new_K = ((uint16_t)payload[6] << 8) | (uint16_t)payload[7];
            uint16_t new_delay = ((uint16_t)payload[8] << 8) | (uint16_t)payload[9];
            uint8_t status = STATUS_OK;

            if (!token || !cmd_id || new_N == 0 || new_delay < 50 || new_delay > 60000) {
                status = STATUS_REJECTED;
            } else if (token == journal.token && (journal.command != cmd_id ||
                       journal.n != new_N || journal.k != new_K || journal.delay != new_delay)) {
                status = STATUS_REJECTED;
            } else if (s_have_rule_cmd && token == session) {
                status = (cmd_id == s_last_rule_cmd_id && new_N == s_last_rule_N && new_K == s_last_rule_K &&
                          new_delay == s_last_rule_delay_ms)
                             ? STATUS_DUPLICATE : STATUS_REJECTED;
            }

            if (status == STATUS_OK) {
                benchmarking=false;
                bench_select(0);
                session = token;
                highest = active_id = 0;
                s_rule_N = new_N;
                s_rule_K = new_K;
                s_insp_delay_ms = new_delay;
                memset(s_job_cache, 0, sizeof(s_job_cache));
                s_job_cache_pos = 0;
                s_have_rule_cmd = true;
                s_last_rule_cmd_id = cmd_id;
                s_last_rule_N = new_N;
                s_last_rule_K = new_K;
                s_last_rule_delay_ms = new_delay;
                if (journal.token == token) {
                    highest = journal.id;
                    if (journal.done) {
                        cache_job(journal.id, journal.part, journal.verdict);
                    } else {
                        active_id = journal.id;
                        active_part = journal.part;
                        finish_us = esp_timer_get_time() + 1000LL*s_insp_delay_ms;
                    }
                }
            }

            ESP_LOGI(TAG, "Config command: N=%u, K=%u, Delay=%u ms (cmd_id=%lu, status=%u)",
                     new_N, new_K, new_delay, (unsigned long)cmd_id, status);

            /* Reply with Rule ACK */
            uint8_t ack_payload[9];
            memcpy(ack_payload+5, payload+10, 4);
            memcpy(&ack_payload[0], &payload[0], 4);
            ack_payload[4] = status;
            send_tcp_msg(MSG_RULE_ACK, ack_payload, sizeof(ack_payload));
        }
        break;

    case MSG_JOB_REQ:
        if (len == 12 && s_have_rule_cmd && read32(payload+8) == session) {
            send_tcp_msg(0x14, payload, 12);
            uint32_t job_id = ((uint32_t)payload[0] << 24) | ((uint32_t)payload[1] << 16) |
                              ((uint32_t)payload[2] << 8)  | ((uint32_t)payload[3]);
            uint32_t part_id = ((uint32_t)payload[4] << 24) | ((uint32_t)payload[5] << 16) |
                               ((uint32_t)payload[6] << 8)  | ((uint32_t)payload[7]);

            /* Duplicate suppression with job/part consistency validation. */
            cached_job_t *cached = find_cached_job(job_id);
            if (cached != NULL) {
                if (cached->part_id != part_id) {
                    ESP_LOGE(TAG, "job_id=%lu reused with a different part_id", (unsigned long)job_id);
                    send_job_accepted(job_id, part_id, STATUS_REJECTED);
                    return;
                }
                ESP_LOGW(TAG, "Duplicate job_id=%lu received; returning cached result", (unsigned long)job_id);
                send_job_accepted(job_id, part_id, STATUS_DUPLICATE);
                send_job_result(job_id, part_id, cached->verdict);
                return;
            }

            if (!job_id || !part_id || active_id || job_id <= highest) {
                bool retry = active_id && active_id == job_id && active_part == part_id;
                send_job_accepted(job_id, part_id, retry ? STATUS_DUPLICATE : STATUS_REJECTED);
                return;
            }
            highest = active_id = job_id;
            active_part = part_id;
            checkpoint(0, 0);
            send_job_accepted(job_id, part_id, STATUS_OK);
            finish_us = esp_timer_get_time() + 1000LL*s_insp_delay_ms;
        }
        break;

    case MSG_JOB_RESULT_ACK:
        if (len >= 4) {
            uint32_t job_id = ((uint32_t)payload[0] << 24) | ((uint32_t)payload[1] << 16) |
                              ((uint32_t)payload[2] << 8)  | ((uint32_t)payload[3]);
            ESP_LOGI(TAG, "Gateway acknowledged completion for job_id=%lu", (unsigned long)job_id);
        }
        break;

    default:
        ESP_LOGW(TAG, "Unknown message type: 0x%02X", type);
        break;
    }
}

static void tcp_client_task(void *pvParameters)
{
    (void)pvParameters;
    static char rx_buffer[1025];
    int64_t lost_at=esp_timer_get_time();

    while (1) {
        // No socket exists here. Recheck the journal under the worker lock.
        if (esp_timer_get_time()-lost_at >= OFFLINE_LIMIT_US) {
            xSemaphoreTake(work_lock,portMAX_DELAY);
            esp_ota_img_states_t state;
            esp_err_t check=esp_ota_get_state_partition(esp_ota_get_running_partition(),&state);
            bool stable=(check==ESP_ERR_NOT_FOUND || (check==ESP_OK &&
                (state==ESP_OTA_IMG_VALID || state==ESP_OTA_IMG_UNDEFINED)));
            if (stable && !ready && !active_id && !update && !benchmarking &&
                !(journal.id && !journal.done) && !sensor_bad &&
                esp_sleep_enable_timer_wakeup(RETRY_SLEEP_US)==ESP_OK) {
                ESP_LOGW(TAG,"POWER offline over 90s, deep sleep 15s");
                if (esp_wifi_stop()==ESP_OK) esp_deep_sleep_start();
            }
            xSemaphoreGive(work_lock);
        }
        if (!(xEventGroupWaitBits(s_wifi_event_group, WIFI_CONNECTED_BIT, false, true,
                                  pdMS_TO_TICKS(1000)) & WIFI_CONNECTED_BIT)) continue;

        char host[16];
        gateway_address(host);
        ESP_LOGI(TAG, "Connecting to Gateway TCP server at %s:%d...", host, GATEWAY_PORT);

        static unsigned retry=1;
        if (!open_channel(host)) {
            if (phone && retry>=8) {
                use_fallback=true;
                esp_wifi_disconnect();
            }
            vTaskDelay(pdMS_TO_TICKS(retry*1000));
            if (retry<8) retry*=2;
            continue;
        }
        bench_gateway(host);
        retry=1;
        esp_ota_img_states_t state;
        const esp_partition_t *boot=esp_ota_get_running_partition();
        if (esp_ota_get_state_partition(boot,&state)==ESP_OK && state==ESP_OTA_IMG_PENDING_VERIFY)
            ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
        xSemaphoreTake(work_lock,portMAX_DELAY);
        last_work=esp_timer_get_time();
        ready=true;
        xSemaphoreGive(work_lock);
        send_tcp_msg(0x64, (const uint8_t*)boot->label,strlen(boot->label));
        /* The production receipt and acceptance are separate small messages. */
        int no_delay = 1;
        if (setsockopt(s_sock, IPPROTO_TCP, TCP_NODELAY, &no_delay, sizeof(no_delay)) != 0) {
            ESP_LOGW(TAG, "TCP_NODELAY unavailable");
        }
        ESP_LOGI(TAG, "Successfully connected to Gateway TCP server!");

        /* Packet reader with 2-byte length-prefix framing */
        while (1) {
            uint8_t hdr[2];
            int n = recv_exact(s_sock, hdr, sizeof(hdr));
            if (n != sizeof(hdr)) {
                ESP_LOGW(TAG, "TCP connection closed or error (recv hdr): errno %d", errno);
                break;
            }

            uint16_t body_len = ((uint16_t)hdr[0] << 8) | (uint16_t)hdr[1];
            if (body_len == 0 || body_len > sizeof(rx_buffer)) {
                ESP_LOGE(TAG, "Invalid frame length: %u", body_len);
                break;
            }

            n = recv_exact(s_sock, rx_buffer, body_len);
            if (n != body_len) {
                ESP_LOGW(TAG, "TCP connection closed (recv body): errno %d", errno);
                break;
            }

            uint8_t msg_type = (uint8_t)rx_buffer[0];
            const uint8_t *payload = (const uint8_t *)&rx_buffer[1];
            uint16_t payload_len = body_len - 1;

            xSemaphoreTake(work_lock, portMAX_DELAY);
            process_message(msg_type, payload, payload_len);
            xSemaphoreGive(work_lock);
        }

        xSemaphoreTake(work_lock, portMAX_DELAY);
        /* Keep the active timer and duplicate cache across a TCP outage. */
        benchmarking=false;
        bench_select(0);
        abort_update();
        xSemaphoreTake(s_sock_mutex,portMAX_DELAY);
        ready=false;
        lost_at=esp_timer_get_time();
        s_sock=-1;
        esp_tls_conn_destroy(channel);
        channel=NULL;
        xSemaphoreGive(s_sock_mutex);
        xSemaphoreGive(work_lock);
        vTaskDelay(pdMS_TO_TICKS(TCP_RETRY_DELAY_MS));
    }
}

static void heartbeat_task(void *pvParameters)
{
    (void)pvParameters;
    while (1) {
        /* A disconnected candidate must not strand the board in a new slot. */
        if (!ready && esp_timer_get_time()>90000000) {
            esp_ota_img_states_t state;
            if (esp_ota_get_state_partition(esp_ota_get_running_partition(),&state)==ESP_OK &&
                state==ESP_OTA_IMG_PENDING_VERIFY)
                esp_ota_mark_app_invalid_rollback_and_reboot();
        }
        if (ready) {
            uint32_t uptime_s = (uint32_t)(esp_timer_get_time() / 1000000);
            uint8_t payload[11];
            payload[0] = (uint8_t)((uptime_s >> 24) & 0xFF);
            payload[1] = (uint8_t)((uptime_s >> 16) & 0xFF);
            payload[2] = (uint8_t)((uptime_s >> 8) & 0xFF);
            payload[3] = (uint8_t)(uptime_s & 0xFF);

            payload[4] = (uint8_t)((s_inspected_count >> 24) & 0xFF);
            payload[5] = (uint8_t)((s_inspected_count >> 16) & 0xFF);
            payload[6] = (uint8_t)((s_inspected_count >> 8) & 0xFF);
            payload[7] = (uint8_t)(s_inspected_count & 0xFF);

            payload[8]=sensor_bad ? 2 : idle ? 1 : 0;
            wifi_ps_type_t actual;
            payload[9]=esp_wifi_get_ps(&actual)==ESP_OK ? (uint8_t)actual : 255;
            payload[10]=timer_wake;
            send_tcp_msg(MSG_HEARTBEAT, payload, sizeof(payload));
        }
        vTaskDelay(pdMS_TO_TICKS(idle ? 3000 : 1500));
    }
}

void app_main(void)
{
    timer_wake=esp_sleep_get_wakeup_cause()==ESP_SLEEP_WAKEUP_TIMER;
    if (timer_wake) ESP_LOGW(TAG,"POWER deep sleep timer wake");
    esp_err_t ret = nvs_flash_init();
    ESP_ERROR_CHECK(ret);
    ESP_ERROR_CHECK(nvs_open("inspection", NVS_READWRITE, &store_handle));
    size_t size = sizeof(journal);
    ret = nvs_get_blob(store_handle, "last", &journal, &size);
    if (ret != ESP_ERR_NVS_NOT_FOUND) {
        ESP_ERROR_CHECK(ret);
        ESP_ERROR_CHECK(size == sizeof(journal) ? ESP_OK : ESP_ERR_INVALID_SIZE);
    }

    s_sock_mutex = xSemaphoreCreateMutex();

    ESP_LOGI(TAG, "Starting ESP32 B Inspection Station...");
    gpio_config_t sensor={.pin_bit_mask=1ULL<<27, .mode=GPIO_MODE_INPUT, .pull_up_en=GPIO_PULLUP_ENABLE};
    ESP_ERROR_CHECK(gpio_config(&sensor));
    work_lock = xSemaphoreCreateMutex();
    configASSERT(work_lock);
    xTaskCreate(inspection_task, "inspection", 6144, NULL, 4, NULL);
    const esp_timer_create_args_t reconnect_args = {.callback=retry_wifi, .name="wifi_retry"};
    ESP_ERROR_CHECK(esp_timer_create(&reconnect_args, &reconnect_timer));
    wifi_init_sta();
    bench_init();

    xTaskCreate(tcp_client_task, "tcp_client_task", 12288, NULL, 5, NULL);
    xTaskCreate(heartbeat_task, "heartbeat_task", 6144, NULL, 2, NULL);
}
