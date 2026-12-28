#include <stdio.h>
#include <stdbool.h>
#include <string.h>
#include <stdatomic.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mqtt_client.h"
#include "config_local.h"
#include "mqtt_config_local.h"
#include "atr.h"
#include "bench.h"

#define REQUEST "mct431/atr/request"
#define RESPONSE "mct431/atr/reply"
static atomic_uint selected;

static esp_mqtt_client_handle_t client;
static bool started;
static atomic_uint accepted_host;
void bench_gateway(const char *host) {
    char uri[48];
    snprintf(uri,sizeof uri,"mqtts://%s:8883",host);
    if (started) bench_mqtt(false);
    if (esp_mqtt_client_set_uri(client,uri)==ESP_OK)
        accepted_host=inet_addr(host);
}
void bench_mqtt(bool enable) {
    if (enable==started) return;
    if (enable) {
        started=esp_mqtt_client_start(client)==ESP_OK;
    } else {
        esp_mqtt_client_stop(client);
        started=false;
    }
}
void bench_select(uint16_t id) {
    atomic_store(&selected, id);
    if (!id) bench_mqtt(false);
}

static bool valid(const uint8_t *data, size_t len) {
    uint16_t id;
    return atr_validate(data, len, &id, NULL) == ATR_OK && id >= 32768 && id == atomic_load(&selected);
}

static unsigned word(const uint8_t *p) { return (p[0]<<8)|p[1]; }

static bool transfer(int fd, uint8_t *buf, unsigned len, bool writing) {
    while (len) {
        int n = writing ? send(fd, buf, len, 0) : recv(fd, buf, len, 0);
        if (n <= 0) return false;
        buf += n;
        len -= n;
    }
    return true;
}

static void serve(int fd, bool modbus) {
    uint8_t frame[270], result[ATR_MAX_BYTES];
    unsigned used = 0;
    const unsigned header = modbus ? 7 : 2;
    while (transfer(fd, frame, header, false)) {
        if (modbus && (word(frame+2) || frame[6]!=1 || word(frame+4)<2)) break;
        unsigned n = modbus ? word(frame+4)-1 : word(frame);
        uint8_t *p = frame+header;
        if (!n || n>253 || !transfer(fd, p, n, false)) break;
        if (!modbus) {
            if (!valid(p,n)) continue;
        } else {
            uint8_t fc=p[0];
            if (fc==16) used=0;
            if (fc==16 && n>=6 && word(p+1)==0 && 2*word(p+3)==n-6 &&
                p[5]==n-6 && valid(p+6,n-6)) {
                used=n-6;
                memcpy(result,p+6,used);
                n=5;
            } else if (fc==3 && n==5 && word(p+1)==100 && used &&
                       2*word(p+3)==used && valid(result,used)) {
                p[1]=used;
                memcpy(p+2,result,used);
                n=used+2;
            } else {
                p[0]=fc|0x80;
                p[1]=fc==16 ? 3 : 2;
                n=2;
            }
            frame[4]=0;
            frame[5]=n+1;
        }
        if (!transfer(fd,frame,n+header,true)) break;
    }
}

static void endpoint(void *arg) {
    unsigned port=(uintptr_t)arg;
    bool udp=port==5101;
    struct sockaddr_in local={.sin_family=AF_INET,.sin_port=htons(port)};
    struct sockaddr_in peer;
    for (;;) {
        int fd=socket(AF_INET,udp?SOCK_DGRAM:SOCK_STREAM,0);
        if (fd>=0 && bind(fd,(struct sockaddr*)&local,sizeof(local))==0 &&
            (udp || listen(fd,1)==0)) {
            for (;;) {
                socklen_t size=sizeof(peer);
                if (udp) {
                    uint8_t data[ATR_MAX_BYTES+1];
                    int n=recvfrom(fd,data,sizeof(data),0,(struct sockaddr*)&peer,&size);
                    if (n<0) break;
                    if (peer.sin_addr.s_addr==accepted_host && valid(data,n))
                        sendto(fd,data,n,0,(struct sockaddr*)&peer,size);
                } else {
                    int client=accept(fd,(struct sockaddr*)&peer,&size);
                    if (client<0) break;
                    if (peer.sin_addr.s_addr==accepted_host) {
                        int one=1;
                        struct timeval timeout={.tv_sec=5};
                        setsockopt(client,IPPROTO_TCP,TCP_NODELAY,&one,sizeof(one));
                        setsockopt(client,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout));
                        serve(client,port==502);
                    }
                    close(client);
                }
            }
        }
        if (fd>=0) close(fd);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void mqtt_event(void *arg, esp_event_base_t base, int32_t event, void *ptr) {
    esp_mqtt_event_handle_t e=ptr;
    if (event==MQTT_EVENT_CONNECTED)
        esp_mqtt_client_subscribe(e->client,REQUEST,1);
    if (event==MQTT_EVENT_SUBSCRIBED) {
        // A retained flag from a previous run cannot authorize the first request.
        unsigned id=atomic_load(&selected);
        const char token[2]={(char)(id>>8),(char)id};
        esp_mqtt_client_publish(e->client,"mct431/atr/ready",token,2,1,1);
    }
    if (event==MQTT_EVENT_DATA && !e->retain && e->topic_len==strlen(REQUEST) &&
        !memcmp(e->topic,REQUEST,e->topic_len) && e->data_len==e->total_data_len &&
        valid((const uint8_t*)e->data,e->data_len))
        esp_mqtt_client_publish(e->client,RESPONSE,e->data,e->data_len,e->qos,0);
}

extern const char console_ca[] asm("_binary_console_ca_local_pem_start");
void bench_init(void) {
    const esp_mqtt_client_config_t cfg={
        .broker.address.uri="mqtts://" GATEWAY_IP ":8883",
        .broker.verification.certificate=console_ca,
        .broker.verification.common_name="broker.mct431",
        .credentials.username="station",
        .credentials.authentication.password=STATION_KEY,
        .credentials.client_id="inspection-b",
        .session.last_will={.topic="mct431/atr/ready",.msg="0",.msg_len=1,.qos=1,.retain=1},
        .network.reconnect_timeout_ms=2000
    };
    client=esp_mqtt_client_init(&cfg);
    ESP_ERROR_CHECK(esp_mqtt_client_register_event(client,ESP_EVENT_ANY_ID,mqtt_event,NULL));

    xTaskCreate(endpoint,"atr_tcp",4096,(void*)5100,4,NULL);
    xTaskCreate(endpoint,"atr_udp",4096,(void*)5101,4,NULL);
    xTaskCreate(endpoint,"atr_mb",4096,(void*)502,4,NULL);
}
