obj-$(CONFIG_TOUCHSCREEN_NX302J_OVT) += nx302j_ovt.o

nx302j_ovt-y := ztp_core.o ztp_report_algo.o ztp_state_change.o lcd_state_notify.o \
                    omnivision_common_interface.o \
                    omnivision_tcm_core.o \
                    omnivision_tcm_touch.o \
                    omnivision_tcm_device.o \
                    omnivision_tcm_testing.o \
                    omnivision_tcm_recovery.o \
                    omnivision_tcm_diagnostics.o \
                    omnivision_tcm_csv_parser.o \
                    omnivision_tcm_spi.o \
                    omnivision_tcm_zeroflash.o

ccflags-y += -I$(src)
ccflags-y += -I$(src)/include
ccflags-y += -I$(src)/firmware_config/rose

# Vendor Kconfig symbols the sources test with #ifdef.
ccflags-y += -DCONFIG_TOUCHSCREEN_OMNIVISION_TCM
ccflags-y += -DCONFIG_TOUCHSCREEN_OMNIVISION_TCM_SPI
ccflags-y += -DCONFIG_TOUCHSCREEN_LCD_NOTIFY

# 6.x renames / removals, same shims as the FocalTech port:
ccflags-y += -DPDE_DATA=pde_data
ccflags-y += -Dstrlcpy=strscpy
ccflags-y += -DHAVE_UNLOCKED_IOCTL
