#ifndef PROTOCOL_A_H
#define PROTOCOL_A_H

#include <stdint.h>

/* Application message types for ESP32 A <-> Gateway (carried inside SLIP frames) */
#define FT_ACK            0x02   /* ESP32 A -> Gateway: ACK flag, seq echoes command id */
#define FT_CMD_CONFIG     0x10   /* Gateway -> ESP32 A: [session: 4B, target_count: 4B, cycle_ms: 2B] */
#define FT_CMD_START      0x11   /* Gateway -> ESP32 A: [session: 4B] */
#define FT_CMD_PAUSE      0x12   /* Gateway -> ESP32 A: [session: 4B] */
#define FT_CMD_RESUME     0x13   /* Gateway -> ESP32 A: [session: 4B] */
#define FT_CMD_STOP       0x14   /* Gateway -> ESP32 A: [session: 4B] */

#define FT_PART_PRODUCED  0x20   /* ESP32 A -> Gateway: [part_id: 4B, timestamp_ms: 4B, session: 4B] */
#define FT_PART_ACK       0x21   /* Gateway -> ESP32 A: [part_id: 4B, queue_status: 1B, session: 4B] */

#define FT_HEARTBEAT      0x70   /* ESP32 A -> Gateway: [state: 1B, produced: 4B] */
#define FT_HELLO          0x7F   /* ESP32 A -> Gateway: boot notification */

/* ACK payload flags (byte 0 of FT_ACK) */
#define ACK_EXECUTED      0x00
#define ACK_DUPLICATE     0x01
#define ACK_REJECTED      0x02

/* Queue backpressure status in FT_PART_ACK */
#define QUEUE_STATUS_OK   0x00
#define QUEUE_STATUS_FULL 0x01

/* Production Station Operating States */
typedef enum {
    PROD_STATE_IDLE    = 0,
    PROD_STATE_RUNNING = 1,
    PROD_STATE_PAUSED  = 2,
    PROD_STATE_FAULT   = 3
} prod_state_t;

#endif /* PROTOCOL_A_H */
