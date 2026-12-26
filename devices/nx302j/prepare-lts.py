#!/usr/bin/env python3
"""Apply the common UMS9620 hooks to a clean linux-lts-e5 candidate."""
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
REV = '020b970e351eee3887e6caaf2d653926e7086e44'


def platform_config(base):
    required = {'CONFIG_SPRD_UMS9620_CLK=y', 'CONFIG_PINCTRL_SPRD_QOGIRN6PRO=y',
                'CONFIG_SCSI_UFS_SPRD_QOGIRN6PRO=y'}
    if not required.issubset(base.splitlines()):
        raise ValueError('Expected NX302J UFS baseline')
    shared = (HERE.parents[1]/'upstream/e5-mainline.config').read_text()
    prefixes = ('CONFIG_UNISOC_', 'CONFIG_SC23XX=', 'CONFIG_UMW2652=', 'CONFIG_SDIOHAL=',
                'CONFIG_WCN_', 'CONFIG_MAILBOX=', 'CONFIG_SPRD_TIME_SYNC', 'CONFIG_SPRD_TSHM=',
                'CONFIG_SPRD_SYSTIMER=', 'CONFIG_SPRD_DMA=', 'CONFIG_CFG80211_WEXT=',
                'CONFIG_REGULATOR=', 'CONFIG_REGULATOR_',
                'CONFIG_MFD_SC27XX_PMIC=')
    inherited = [
        line for line in shared.splitlines()
        if line.startswith(prefixes)
        and not line.startswith('CONFIG_REGULATOR_UMP9621=')
    ]
    # NX302J known-good uses UMP9620 only. Enabling UMP9621 on the clean
    # rebuild produced DPU/DPHY timeouts and CPU5 hard lockup.
    inherited.append('# CONFIG_REGULATOR_UMP9621 is not set')
    return base + '\n' + '\n'.join(inherited)


def validate(config):
    lines = config.splitlines()
    if 'CONFIG_CMA=y' in lines or 'CONFIG_DMA_CMA=y' in lines:
        raise ValueError('NX302J TD4160 requires the verified non-CMA allocation path')
    if 'CONFIG_REGULATOR_UMP9621=y' in lines or 'CONFIG_REGULATOR_UMP9621=m' in lines:
        raise ValueError('NX302J known-good requires CONFIG_REGULATOR_UMP9621 disabled')
    builtin = '''SPRD_UMS9620_CLK PINCTRL_SPRD_QOGIRN6PRO SCSI_UFS_SPRD_QOGIRN6PRO
        MFD_SC27XX_PMIC REGULATOR REGULATOR_UMP9620
        SPRD_THERMAL_R5P0 USB_SPRD_UMS9620_SSPHY USB_SC27XX_TYPEC
        UMP9620_PMIC_WATCHDOG SUSPEND IOMMU_SUPPORT DRM_SPRD_DSI DRM_SPRD_DPU0
        BT_HCIUART_SPRD BT_HIDP UHID INPUT_UINPUT
        CHARGER_BQ256XX FUEL_GAUGE_UMP96XX SC27XX_ADC
        NVMEM_SC27XX_EFUSE TRUSTY BOOT_CONFIG BOOT_CONFIG_FORCE
        PM_WAKELOCKS SND_DYNAMIC_MINORS'''.split()
    modules = '''TOUCHSCREEN_NX302J_OVT SPI_SPRD DRM_PANFROST UNISOC_IOMMU UNISOC_DISP UNISOC_WCN_BT UNISOC_WCN_BSP
        UNISOC_WLAN_COMBO UNISOC_SIPC_SETH SND_SOC_UNISOC_CARD INPUT_SC27XX_VIBRA
        SND_SOC_UNISOC_PA_AW87XXX SND_SOC_UNISOC_CODEC_UMP9620'''.split()
    required = {'CONFIG_' + key + '=y' for key in builtin}
    required.update('CONFIG_' + key + '=m' for key in modules)
    missing = required.difference(lines)
    if 'CONFIG_PM_WAKELOCKS_LIMIT=0' not in lines:
        missing.add('CONFIG_PM_WAKELOCKS_LIMIT=0')
    cmdline = next((line.split('=', 1)[1].strip('"') for line in config.splitlines()
                    if line.startswith('CONFIG_CMDLINE=')), '')
    missing.update({'fw_devlink=permissive', 'pd_ignore_unused', 'regulator_ignore_unused',
                    'clk_ignore_unused'}.difference(cmdline.split()))
    if missing:
        raise ValueError('Missing NX302J requirements: ' + ', '.join(sorted(missing)))
    if '# CONFIG_REGULATOR_UMP9621 is not set' not in lines:
        raise ValueError('NX302J known-good requires CONFIG_REGULATOR_UMP9621 disabled')
    if 'CONFIG_FUEL_GAUGE_SC27XX=y' in lines:
        raise ValueError('NX302J must use the upstream UMP96xx fuel gauge')


def own_charger(kernel):
    if not (kernel/'drivers/power/supply/bq256xx_charger.c').is_file():
        raise ValueError('Missing NX302J BQ256xx charger')


def prepare(kernel, vendor=None):
    root = Path(kernel).resolve()
    def git(*args):
        return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
    if git('rev-parse','HEAD') != REV or git('status','--porcelain'):
        raise ValueError('Expected clean linux-lts-e5 ' + REV)
    if vendor is None:
        raise ValueError('Expected --vendor-kernel with NX302J touch sources')
    runpy.run_path(str(HERE/'touch-lts.py'))['install'](root, vendor)
    # Use upstream platform code without importing CX60 charger, touch
    # or panel timings. Display clocks need NX302J-specific verification.
    runpy.run_path(str(HERE.parent/'m8/prepare-kernel.py'))['apply'](
        root, recipient='nx302j', charger_adapter=own_charger)
    for name in ['ufs','display-pipeline','display-dsi-fifo','dwc3-sink-start',
                 'display-bindings','display-resume-planes']:
        runpy.run_path(str(HERE.parent/'common'/(name+'.py')))['apply'](root)
    runpy.run_path(str(HERE/'marlin3-lts.py'))['prepare'](root)
    runpy.run_path(str(HERE/'display-lts.py'))['apply'](root)
    # Preserve candidate10's UMP9620 duplicate calib cell fix across rebuilds.
    subprocess.run(['git', 'apply', '-'], cwd=root, check=True,
                   input=(HERE/'efuse-ump9620-lts.patch').read_text().encode())
    runpy.run_path(str(HERE/'charge-recovery-lts.py'))['apply'](root)
    runpy.run_path(str(HERE/'fuel-gauge-lts.py'))['apply'](root)
    runpy.run_path(str(HERE/'sipa-lts.py'))['apply'](root)
    # NX302J stock sound@0 has extral-iic-pa=2 and aw87xxx@58. The HAL
    # selects profile_switch_0. Use the board-local AW87xxx source hooks,
    # which match the candidate8 compiled logic and keep NX calibration.
    for name in ('audio', 'audio-dapm'):
        runpy.run_path(str(HERE/(name+'.py')))['apply'](root)


if __name__ == '__main__':
    import sys
    prepare(*sys.argv[1:])

