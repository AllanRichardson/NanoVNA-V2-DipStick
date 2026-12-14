#!/bin/bash
# Build the SAA-2 (3" Zeenko, board_v2_2, ILI9341 320x240) DipStick firmware.
# Mirrors build-saa2n.sh but WITHOUT -DDISPLAY_ST7796 (ILI9341 default driver).
#   ./build-saa2.sh          DipStick build (DT=1)
#   ./build-saa2.sh stock    stock V2 UI (DT=0)
set -euo pipefail
cd "$(dirname "$0")"
command -v arm-none-eabi-gcc >/dev/null 2>&1 || { echo "arm-none-eabi-gcc not found in PATH"; exit 1; }
MODE=${1:-dt}
LD=${LD:-./gd32f303cc_with_bootloader_saa2n.ld}
# NOTE: no -DDISPLAY_ST7796 -> uses the ILI9341 320x240 driver (the 3" SAA-2 panel)
COMMON="-DSWEEP_POINTS_MAX=201 -DDEFAULT_UI_OPTIONS=1"
if [ "$MODE" = stock ]; then
  FLAGS="$COMMON -DSAVEAREA_MAX=7"; DT=0
else
  FLAGS="$COMMON -DSAVEAREA_MAX=5 -DSAVEAREA_BYTES_CFG=12288 -DAPP_FLASH_END=0x08030000 -DDT_W=240 -DDT_H=320 -DLCD_WIDTH=320 -DLCD_HEIGHT=240${CHECK:+ -DDT_LAYOUT_CHECK}"; DT=1
fi
# libopencm3 setup (same as build-saa2n.sh)
[ -f libopencm3/include/libopencm3/stm32/f1/nvic.h ] || \
  make -C libopencm3 include/libopencm3/stm32/f1/irq.json.genhdr
[ -f libopencm3/lib/libopencm3_gd32f3_nofpu.a ] || \
  make -C libopencm3 SRCLIBDIR="$PWD/libopencm3/lib" TARGETS="gd32/f3_nofpu"
make clean >/dev/null
LOG=build-saa2.log
make -j3 -o "$LD" BOARDNAME=board_v2_2 EXTRA_CFLAGS="$FLAGS" LDSCRIPT="$LD" DT=$DT >"$LOG" 2>&1 || { grep -E "error|Error" "$LOG" | head -40; exit 1; }
grep -A2 "Memory region" "$LOG"
VT=$(arm-none-eabi-nm binary.elf | awk '$3=="vector_table"{print $1}')
[ "$VT" = 08004000 ] || { echo "vector_table at $VT, expected 08004000"; exit 1; }
cp binary.bin ../saa2-dipstick-$MODE.bin
cp binary.elf ../saa2-dipstick-$MODE.elf
echo "OK: SAA-2 $MODE build, vector_table 0x$VT, $(stat -c %s binary.bin) bytes"
