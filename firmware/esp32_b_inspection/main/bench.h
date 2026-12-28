#pragma once
#include <stdint.h>
void bench_init(void);
void bench_select(uint16_t test_id);

#include <stdbool.h>
void bench_mqtt(bool enable);

void bench_gateway(const char *host);
