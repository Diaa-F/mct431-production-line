idf_component_register(SRCS "main.c" "bench.c" "../../common/atr.c" "../../esp32_a_production/main/crc16.c"
                        INCLUDE_DIRS "." "../../common" "../../esp32_a_production/main"
                        REQUIRES esp_wifi esp_netif esp_event nvs_flash lwip esp_timer esp-tls app_update esp_app_format esp_driver_gpio
                        EMBED_TXTFILES "ca.local.pem" "cert.local.pem" "key.local.pem" "console_ca.local.pem")
