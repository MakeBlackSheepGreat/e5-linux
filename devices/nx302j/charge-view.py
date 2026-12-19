"""Generate the NX302J battery card from the shipping t551m view."""
from pathlib import Path

UPSTREAM = Path(__file__).resolve().parents[2] / 'openwrt/luci-app-t551m'
VIEW = 'www/luci-static/resources/mu300/charge.js'


def render():
    text = (UPSTREAM / 'htdocs' / VIEW[4:]).read_text(encoding='utf8')

    def adapt(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError('Review t551m charge view change at ' + old[:40])
        text = text.replace(old, new)

    # No charger-mode hook on c13. Preserve the existing preference.
    adapt('插电直接启动 OpenWrt', '插电直接启动 OpenWrt（当前固件不支持）')
    adapt('关机后插电，跳过充电动画并启动系统。关闭此选项保留关机充电；下次启动生效。',
          '当前固件支持充电阈值、临时充满和手动暂停。')
    adapt("'enabled','power_on','start','stop','save','once'", "'enabled','start','stop','save','once','pause'")
    adapt("q('power_on').checked ? '1' : '0'", "state.power_on ? '1' : '0'")
    # Keep the two c13 manual controls on their original RPC name.
    adapt('function message(', """var pause = rpc.declare({object:'mu300-charge',method:'pause',expect:{'':{}},nobatch:true});
var resume = rpc.declare({object:'mu300-charge',method:'resume',expect:{'':{}},nobatch:true});

function message(""")
    adapt('临时充满一次</button>', '临时充满一次</button><button type="button" class="mud-btn" data-charge="pause" disabled>暂停电池充电</button>')
    adapt("s.online && s.stopped ?", "s.pending ? '等待恢复受电' : s.paused ? '已手动暂停' : s.online && s.stopped ?")
    adapt("q('enabled').checked =", "q('pause').textContent = M.translate(s.paused ? '恢复自动充电' : '暂停电池充电');\n\t\t\tq('enabled').checked =")
    adapt("q('once').onclick =", "q('pause').onclick = function() { if (state.available) return perform(state.paused ? resume : pause, true); };\n\t\tq('once').onclick =")
    return text.encode()
