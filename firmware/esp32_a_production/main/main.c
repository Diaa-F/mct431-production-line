/*
 * ESP32 A - Production Station (Phase 2)
 *
 * Communicates with Gateway over wired USB serial (UART0) using SLIP framing,
 * CRC-16/CCITT-FALSE checksums, and sequence numbers.
 *
 * Generates virtual parts with a configurable production cycle time (cycle_ms)
 * and target count. Maintains operational states: IDLE, RUNNING, PAUSED, FAULT.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_err.h"
#include "esp_timer.h"
#include "soc/uart_pins.h"

#include "frame.h"
#include "atr.h"
#include "protocol_a.h"
#include "slip.h"

#define LINK_UART       UART_NUM_0
#define LINK_BAUD       115200
#define RX_BUF_SIZE     2048
#define LED_GPIO        2       /* Blue LED on DevKit boards */

/* State variables */
static prod_state_t s_state = PROD_STATE_IDLE;
static uint32_t     s_target_count = 0;
static uint32_t     s_produced_count = 0;
static uint32_t     s_current_part_id = 0;
static uint16_t     s_cycle_ms = 1000;      /* Default 1000 ms cycle */
static bool         s_throttled = false;

static SemaphoreHandle_t state_lock;
static uint32_t session;
static uint32_t pending;
static unsigned attempts;
static int64_t due;
static uint8_t seen[8192];  /* One bit per operator command ID for this batch. */
static bool started;

static uint32_t read32(const uint8_t *p)
{
    return ((uint32_t)p[0]<<24) | ((uint32_t)p[1]<<16) | ((uint32_t)p[2]<<8) | p[3];
}

/* Outgoing sequence counter */
static uint16_t     s_tx_seq = 0;

/* Buffers */
static uint8_t      s_rx_raw[256];
static uint8_t      s_packet[FRAME_MAX_LEN];
static uint8_t      s_tx_raw[2 * FRAME_MAX_LEN + 2];
static slip_decoder_t s_decoder;
static SemaphoreHandle_t s_tx_mutex;

static void uart_setup(void)
{
    const uart_config_t cfg = {
        .baud_rate = LINK_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    ESP_ERROR_CHECK(uart_driver_install(LINK_UART, RX_BUF_SIZE, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(LINK_UART, &cfg));
    ESP_ERROR_CHECK(uart_set_pin(LINK_UART, U0TXD_GPIO_NUM, U0RXD_GPIO_NUM,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
}

static void led_setup(void)
{
#if LED_GPIO >= 0
    gpio_reset_pin((gpio_num_t)LED_GPIO);
    gpio_set_direction((gpio_num_t)LED_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level((gpio_num_t)LED_GPIO, 0);
#endif
}

static void led_toggle(void)
{
#if LED_GPIO >= 0
    static uint32_t s_led = 0;
    s_led ^= 1u;
    gpio_set_level((gpio_num_t)LED_GPIO, s_led);
#endif
}

static void send_slip_frame(uint8_t type, uint16_t seq, const uint8_t *payload, uint16_t len)
{
    if (xSemaphoreTake(s_tx_mutex, pdMS_TO_TICKS(500)) != pdTRUE) return;
    uint8_t frame_buf[FRAME_MAX_LEN];
    size_t frame_len = frame_build(frame_buf, sizeof(frame_buf), type, seq, payload, len);
    if (frame_len == 0) {
        xSemaphoreGive(s_tx_mutex);
        return;
    }

    size_t slip_len = slip_encode(frame_buf, frame_len, s_tx_raw, sizeof(s_tx_raw));
    if (slip_len > 0) {
        uart_write_bytes(LINK_UART, (const char *)s_tx_raw, slip_len);
    }
    xSemaphoreGive(s_tx_mutex);
}

static void reply(const frame_t *f, uint8_t status)
{
    uint8_t data[] = {status, f->type, session>>24, session>>16, session>>8, session};
    send_slip_frame(FT_ACK, f->seq, data, sizeof(data));
}

static void send_heartbeat(void)
{
    uint8_t payload[5];
    payload[0] = (uint8_t)s_state;
    payload[1] = (uint8_t)((s_produced_count >> 24) & 0xFF);
    payload[2] = (uint8_t)((s_produced_count >> 16) & 0xFF);
    payload[3] = (uint8_t)((s_produced_count >> 8) & 0xFF);
    payload[4] = (uint8_t)(s_produced_count & 0xFF);

    s_tx_seq++;
    send_slip_frame(FT_HEARTBEAT, s_tx_seq, payload, sizeof(payload));
}

static void send_part_produced(uint32_t part_id)
{
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);
    uint8_t payload[12] = {[8]=session>>24, session>>16, session>>8, session};

    payload[0] = (uint8_t)((part_id >> 24) & 0xFF);
    payload[1] = (uint8_t)((part_id >> 16) & 0xFF);
    payload[2] = (uint8_t)((part_id >> 8) & 0xFF);
    payload[3] = (uint8_t)(part_id & 0xFF);

    payload[4] = (uint8_t)((now_ms >> 24) & 0xFF);
    payload[5] = (uint8_t)((now_ms >> 16) & 0xFF);
    payload[6] = (uint8_t)((now_ms >> 8) & 0xFF);
    payload[7] = (uint8_t)(now_ms & 0xFF);

    s_tx_seq++;
    send_slip_frame(FT_PART_PRODUCED, s_tx_seq, payload, sizeof(payload));
    led_toggle();
}

static void handle_rx_frame(const frame_t *f)
{
    if (f->type == FT_PART_ACK) {
        if (f->len != 9 || read32(f->payload+5) != session || f->payload[4] > 1) return;
        uint32_t id = read32(f->payload);
        if (id && id == pending) {
            pending = 0;
            due += 1000LL*s_cycle_ms - 500000;
            s_produced_count++;
            s_throttled = f->payload[4] == QUEUE_STATUS_FULL;
            if (s_produced_count == s_target_count && s_state != PROD_STATE_FAULT)
                s_state = PROD_STATE_IDLE;
        } else if (!id && !pending && !f->payload[4]) {
            s_throttled = false;
        }
        return;
    }
    if (!f->seq || (f->type == FT_CMD_CONFIG ?
        (f->len != 10 && f->len != 15) : f->len != 4)) return;
    uint32_t token = read32(f->payload);
    if (!token) return;
    if (f->type == FT_CMD_CONFIG) {
        uint32_t count = read32(f->payload+4);
        uint16_t cycle = (f->payload[8]<<8) | f->payload[9];
        uint32_t offset = f->len == 15 ? read32(f->payload+10) : 0;
        if (offset > count || (f->len == 15 && f->payload[14] > 1)) return;
        if (token == session) {
            reply(f, count == s_target_count && cycle == s_cycle_ms ? ACK_DUPLICATE : ACK_REJECTED);
            return;
        }
        if (!count || count > 10000 || cycle < 50 || cycle > 60000) return;
        session = token;
        memset(seen, 0, sizeof(seen));
        started = false;
        s_target_count = count;
        s_cycle_ms = cycle;
        pending = 0;
        s_produced_count = s_current_part_id = offset;
        s_throttled = f->len == 15 && f->payload[14];
        s_state = PROD_STATE_IDLE;
        reply(f, ACK_EXECUTED);
        return;
    }
    if (token != session) return;
    uint8_t *slot = &seen[f->seq/8], bit = 1u << (f->seq%8);
    if (*slot & bit) { reply(f, ACK_DUPLICATE); return; }
    if (f->type == FT_CMD_START && !started && s_produced_count < s_target_count && s_state == PROD_STATE_IDLE) {
        started = true;
        due = esp_timer_get_time() + 1000LL*s_cycle_ms;
        s_state = PROD_STATE_RUNNING;
    } else if (f->type == FT_CMD_PAUSE && s_state == PROD_STATE_RUNNING) {
        s_state = PROD_STATE_PAUSED;
    } else if (f->type == FT_CMD_RESUME && s_state == PROD_STATE_PAUSED) {
        s_state = PROD_STATE_RUNNING;
    } else if (f->type == FT_CMD_STOP) {
        pending = 0;
        s_state = PROD_STATE_IDLE;
    } else if ((f->type != FT_CMD_PAUSE && f->type != FT_CMD_RESUME) ||
               s_produced_count != s_target_count) {
        reply(f, ACK_REJECTED);
        return;
    }
    *slot |= bit;
    reply(f, ACK_EXECUTED);
}

static void production_task(void *unused)
{
    for (;;) {
        xSemaphoreTake(state_lock, portMAX_DELAY);
        int64_t now = esp_timer_get_time();
        if (s_state == PROD_STATE_RUNNING && !s_throttled && now >= due) {
            if (!pending) {
                pending = ++s_current_part_id;
                attempts = 0;
            }
            if (attempts >= 4) {
                s_state = PROD_STATE_FAULT;
            } else {
                attempts++;
                send_part_produced(pending);
                due = now + 500000;
            }
        }
        xSemaphoreGive(state_lock);
        vTaskDelay(1);
    }
}

static void heartbeat_task(void *pvParameters)
{
    (void)pvParameters;
    while (1) {
        xSemaphoreTake(state_lock, portMAX_DELAY);
        send_heartbeat();
        xSemaphoreGive(state_lock);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

void app_main(void)
{
    state_lock = xSemaphoreCreateMutex();
    configASSERT(state_lock);
    uart_setup();
    led_setup();
    s_tx_mutex = xSemaphoreCreateMutex();
    configASSERT(s_tx_mutex != NULL);
    slip_decoder_init(&s_decoder, s_packet, sizeof(s_packet));

    /* Send hello frame on boot */
    send_slip_frame(FT_HELLO, 0, NULL, 0);

    /* Launch tasks */
    xTaskCreate(production_task, "production_task", 4096, NULL, 5, NULL);
    xTaskCreate(heartbeat_task, "heartbeat_task", 2048, NULL, 2, NULL);

    while (1) {
        int n = uart_read_bytes(LINK_UART, s_rx_raw, sizeof(s_rx_raw), pdMS_TO_TICKS(20));
        if (n <= 0) continue;

        for (int i = 0; i < n; i++) {
            size_t pkt_len = 0;
            slip_result_t st = slip_decode_byte(&s_decoder, s_rx_raw[i], &pkt_len);

            if (st == SLIP_PACKET) {
                // Hardware ATR IDs reserve the top bit, disjoint from production frame types.
                if (pkt_len && (s_packet[0] & 0x80)) {
                    xSemaphoreTake(state_lock, portMAX_DELAY);
                    if (s_state == PROD_STATE_IDLE && atr_validate(s_packet, pkt_len, NULL, NULL) == ATR_OK) {
                        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
                        size_t nbytes = slip_encode(s_packet, pkt_len, s_tx_raw, sizeof(s_tx_raw));
                        uart_write_bytes(LINK_UART, s_tx_raw, nbytes);
                        xSemaphoreGive(s_tx_mutex);
                    }
                    xSemaphoreGive(state_lock);
                    continue;
                }
                frame_t frame;
                if (frame_parse(s_packet, pkt_len, &frame) == FRAME_OK) {
                    xSemaphoreTake(state_lock, portMAX_DELAY);
                    handle_rx_frame(&frame);
                    xSemaphoreGive(state_lock);
                }
            }
        }
    }
}
