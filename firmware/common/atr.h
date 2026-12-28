#ifndef MCT431_ATR_H
#define MCT431_ATR_H

#include <stddef.h>
#include <stdint.h>

#define ATR_HEADER 8u
#define ATR_MAX_BYTES 138u

typedef enum {
    ATR_OK = 0,
    ATR_LENGTH,
    ATR_CRC,
    ATR_PAYLOAD
} atr_status_t;

/* No heap or OS dependencies. The caller provides the wire buffer. */
size_t atr_encode(uint8_t *out, size_t capacity, uint16_t test_id,
                  uint32_t seq, uint16_t payload_len);
atr_status_t atr_validate(const uint8_t *record, size_t length,
                          uint16_t *test_id, uint32_t *seq);

#endif
