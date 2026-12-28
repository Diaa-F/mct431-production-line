idf_component_register(SRCS "main.c" "crc16.c" "slip.c" "frame.c" "../../common/atr.c"
                        INCLUDE_DIRS "." "../../common"
                        REQUIRES esp_driver_gpio esp_driver_uart esp_timer)
