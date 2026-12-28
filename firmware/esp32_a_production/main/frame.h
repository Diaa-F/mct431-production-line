#ifndef FRAME_H
#define FRAME_H

#include <stddef.h>
#include <stdint.h>

/* Frame layout before SLIP encoding, multi-byte fields big-endian:
 *
 *   type (1) | seq (2) | len (2) | payload (len bytes) | crc16 (2)
 *
 * crc16 is CRC-16/CCITT-FALSE over type, seq, len and payload. */
#define FRAME_HEADER_LEN  5
#define FRAME_CRC_LEN     2
#define FRAME_OVERHEAD    (FRAME_HEADER_LEN + FRAME_CRC_LEN)
#define FRAME_MAX_PAYLOAD 512
#define FRAME_MAX_LEN     (FRAME_OVERHEAD + FRAME_MAX_PAYLOAD)

typedef struct {
    uint8_t        type;
    uint16_t       seq;
    uint16_t       len;
    const uint8_t *payload;   /* points into the received buffer */
} frame_t;

typedef enum {
    FRAME_OK = 0,
    FRAME_TOO_SHORT,
    FRAME_BAD_CRC,
    FRAME_BAD_LENGTH
} frame_status_t;

/* Returns the frame length written to out, or 0 if it does not fit. */
size_t frame_build(uint8_t *out, size_t out_cap, uint8_t type, uint16_t seq,
                   const uint8_t *payload, uint16_t len);

frame_status_t frame_parse(const uint8_t *raw, size_t raw_len, frame_t *f);

#endif
