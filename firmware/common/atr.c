#include "atr.h"
#include "crc16.h"

static int allowed(uint16_t n)
{
    return n == 16 || n == 64 || n == 128;
}

static uint16_t read16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static void write16(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)(value >> 8);
    p[1] = (uint8_t)value;
}

size_t atr_encode(uint8_t *out, size_t capacity, uint16_t test_id,
                  uint32_t seq, uint16_t payload_len)
{
    size_t body = ATR_HEADER + payload_len;
    if (!out || !allowed(payload_len) || capacity < body + 2) return 0;
    write16(out, test_id);
    write16(out + 2, (uint16_t)(seq >> 16));
    write16(out + 4, (uint16_t)seq);
    write16(out + 6, payload_len);
    for (uint16_t i = 0; i < payload_len; ++i)
        out[ATR_HEADER + i] = (uint8_t)(seq + i);
    write16(out + body, crc16_ccitt(out, body, CRC16_INIT));
    return body + 2;
}

atr_status_t atr_validate(const uint8_t *record, size_t length, uint16_t *test_id, uint32_t *seq)
{
    if (!record || length < ATR_HEADER + 2) return ATR_LENGTH;
    uint16_t n = read16(record + 6);
    if (!allowed(n) || length != ATR_HEADER + n + 2) return ATR_LENGTH;
    if (crc16_ccitt(record, length - 2, CRC16_INIT) != read16(record + length - 2))
        return ATR_CRC;
    uint32_t number = ((uint32_t)read16(record + 2) << 16) | read16(record + 4);
    for (uint16_t i = 0; i < n; ++i)
        if (record[ATR_HEADER + i] != (uint8_t)(number + i)) return ATR_PAYLOAD;
    if (test_id) *test_id = read16(record);
    if (seq) *seq = number;
    return ATR_OK;
}
