#include <string.h>

#include "crc16.h"
#include "frame.h"

static void put_u16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)(v & 0xFFu);
}

static uint16_t get_u16(const uint8_t *p)
{
    return (uint16_t)((p[0] << 8) | p[1]);
}

size_t frame_build(uint8_t *out, size_t out_cap, uint8_t type, uint16_t seq,
                   const uint8_t *payload, uint16_t len)
{
    size_t body_len = FRAME_HEADER_LEN + (size_t)len;

    if (len > FRAME_MAX_PAYLOAD || body_len + FRAME_CRC_LEN > out_cap) {
        return 0;
    }
    out[0] = type;
    put_u16(&out[1], seq);
    put_u16(&out[3], len);
    if (len > 0) {
        memcpy(&out[FRAME_HEADER_LEN], payload, len);
    }
    put_u16(&out[body_len], crc16_ccitt(out, body_len, CRC16_INIT));
    return body_len + FRAME_CRC_LEN;
}

frame_status_t frame_parse(const uint8_t *raw, size_t raw_len, frame_t *f)
{
    if (raw_len < FRAME_OVERHEAD) {
        return FRAME_TOO_SHORT;
    }

    /* Check the CRC before trusting any field, including seq and len. */
    size_t body_len = raw_len - FRAME_CRC_LEN;
    if (crc16_ccitt(raw, body_len, CRC16_INIT) != get_u16(&raw[body_len])) {
        return FRAME_BAD_CRC;
    }

    f->type = raw[0];
    f->seq = get_u16(&raw[1]);
    f->len = get_u16(&raw[3]);
    if ((size_t)f->len != body_len - FRAME_HEADER_LEN) {
        return FRAME_BAD_LENGTH;
    }
    f->payload = &raw[FRAME_HEADER_LEN];
    return FRAME_OK;
}
