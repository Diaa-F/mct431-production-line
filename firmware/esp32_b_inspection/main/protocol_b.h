#ifndef PROTOCOL_B_H
#define PROTOCOL_B_H

#include <stdint.h>

/* Length-prefixed framing inside mutual TLS over TCP:
 * [length (2B, big-endian)] [type (1B)] [payload ((length - 1) bytes)]
 * length is total size of (type + payload).
 */

#define MSG_RULE_CONFIG    0x01  /* Gateway -> ESP32 B: [cmd_id: 4B, N: 2B, K: 2B, delay_ms: 2B] */
#define MSG_RULE_ACK       0x02  /* ESP32 B -> Gateway: [cmd_id: 4B, status: 1B] */

#define MSG_JOB_REQ        0x10  /* Gateway -> ESP32 B: [job_id: 4B, part_id: 4B] */
#define MSG_JOB_ACCEPTED   0x11  /* ESP32 B -> Gateway: [job_id: 4B, part_id: 4B, status: 1B] */
#define MSG_JOB_RESULT     0x12  /* ESP32 B -> Gateway: [job_id: 4B, part_id: 4B, verdict: 1B] */
#define MSG_JOB_RESULT_ACK 0x13  /* Gateway -> ESP32 B: [job_id: 4B] */

#define MSG_HEARTBEAT      0x70  /* ESP32 B -> Gateway: [uptime_s: 4B, inspected_count: 4B, mode: 1B] */

/* Status codes */
#define STATUS_OK          0x00
#define STATUS_DUPLICATE   0x01
#define STATUS_REJECTED    0x02

/* Verdict */
#define VERDICT_FAIL       0x00  /* Rejected part */
#define VERDICT_PASS       0x01  /* Accepted part */

#endif /* PROTOCOL_B_H */
