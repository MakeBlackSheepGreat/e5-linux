"""Generate the shared LuCI charge card with NX302J extensions."""
from pathlib import Path

UPSTREAM = Path(__file__).resolve().parents[2] / "openwrt/luci-app-t551m"
VIEW = "www/luci-static/resources/mu300/charge.js"


def render():
    text = (UPSTREAM / "htdocs" / VIEW[4:]).read_text(encoding="utf8")

    def adapt(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError("Review t551m charge view change at " + old[:40])
        text = text.replace(old, new)

    adapt(
        "'enabled','power_on','start','stop','save','once'",
        "'enabled','power_on','start','stop','save','once','pause'",
    )
    # Pause/resume are NX302J extensions to the native e5-charge controller;
    # both RPC object names route to that same controller.
    adapt(
        "function message(",
        """var pause = rpc.declare({object:'e5-charge',method:'pause',expect:{'':{}},nobatch:true});
var resume = rpc.declare({object:'e5-charge',method:'resume',expect:{'':{}},nobatch:true});

function message(""",
    )
    adapt(
        "临时充满一次</button>",
        "临时充满一次</button><button type=\"button\" class=\"mud-btn\" data-charge=\"pause\" disabled>暂停电池充电</button>",
    )
    adapt(
        "s.online && s.stopped ?",
        "s.pending ? '等待恢复受电' : s.paused ? '已手动暂停' : s.online && s.stopped ?",
    )
    adapt(
        "q('enabled').checked =",
        "q('pause').textContent = M.translate(s.paused ? '恢复自动充电' : '暂停电池充电');\n\t\t\tq('enabled').checked =",
    )
    adapt(
        "q('once').onclick =",
        "q('pause').onclick = function() { if (state.available) return perform(state.paused ? resume : pause, true); };\n\t\tq('once').onclick =",
    )
    return text.encode()
