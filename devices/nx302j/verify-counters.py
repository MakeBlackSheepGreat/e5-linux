#!/usr/bin/env python3
"""给 sc2355 驱动加两个只读计数器，让 wifi-tx / wifi-completion 第一次可实测。

为什么需要这个
--------------
这两条补丁在设备侧没有任何现成指标可读：

  * `dmesg` 只记录失败响应，成功的 `CMD_TX_DATA` 不留痕（实测 grep 计数恒为 0）
  * `/sys/kernel/debug/ieee80211/phy0/` 为空（该驱动直接用 cfg80211，不是 mac80211）
  * `/proc/net/wireless` 全 0；空闲 AP 上 `tx_packets` 10 秒只 +1（beacon 不走 netdev 计数）
  * `_fc_ reset credit` 在两个模块上都出现 2 次，不具区分力
  * `CONFIG_DYNAMIC_DEBUG` 未开启，`pr_debug` 全部被编译掉，无法动态打开

所以在这里加两个**只读**计数器（不改任何控制流、不动返回值），用 `pr_info` 按比例打印：

  1. `sprd_xmit_data2cmd_wq()` 进入次数
     —— 这是 `wifi-tx` 的作用面。该补丁的全部意义就是让 AP 组播**不要**进这里
        （普通 IPv6/ARP 组播改为走受流控的数据队列）。所以：
        发 AP 组播时该计数**保持 0** ⇒ 补丁生效。
  2. `sc2355_add_topop_list()` 里 `sprd_alloc_work()` 失败后走回收分支的次数
     —— 这是 `wifi-completion` 新增的那段代码本身。它一出现就证明：
        补丁的回收路径真的被执行过（基线版本在这里 `return -1`，会丢完成）。

用法
----
    python devices/nx302j/verify-counters.py apply  /path/to/kernel/tree
    python devices/nx302j/verify-counters.py revert /path/to/kernel/tree

`apply` 是幂等的：锚点已被改过则跳过；锚点找不到则报错而不是静默通过。
"""
from __future__ import annotations

import sys
from pathlib import Path

CMD_ANCHOR = """int sprd_xmit_data2cmd_wq(struct sk_buff *skb, struct net_device *ndev)
{
#define FLAG_SIZE 5
"""

CMD_PATCHED = """int sprd_xmit_data2cmd_wq(struct sk_buff *skb, struct net_device *ndev)
{
#define FLAG_SIZE 5
	/* NX302J-VERIFY: 只读计数，用于证明 wifi-tx 让 AP 组播绕开了本函数。
	 * 不改控制流、不动返回值。
	 *
	 * 每次调用都打印。早期版本用 `% 100 == 1` 稀疏打印，导致
	 * 「没有新打印」只能证明计数 < 101，无法区分组播到底有没有走这里
	 * —— 那次的结论因此作废（见 docs/30-hardware/实测-仪表模块计数器有效但粒度不足-20261123.md）。
	 * 测试窗口短，逐次打印的噪声可接受。 */
	{
		static unsigned long nx302j_cmd_cnt;

		++nx302j_cmd_cnt;
		pr_info("NX302J-VERIFY: xmit_data2cmd_wq cnt=%lu proto=0x%04x\\n",
			nx302j_cmd_cnt, ntohs(skb->protocol));
	}
"""

POP_ANCHOR = """int sc2355_add_topop_list(int chn, struct mbuf_t *head,
			  struct mbuf_t *tail, int num)
{
	struct sprd_hif *hif = sc2355_get_hif();
	struct sprd_work *misc_work;
	struct pop_work pop_work;
"""

POP_PATCHED = """/* NX302J-VERIFY: 故障注入开关，见下方 sc2355_add_topop_list() 内的说明。 */
static int nx302j_fail_pop;
module_param(nx302j_fail_pop, int, 0644);
MODULE_PARM_DESC(nx302j_fail_pop,
		 "NX302J-VERIFY: fail the next N pop_work allocations");

int sc2355_add_topop_list(int chn, struct mbuf_t *head,
			  struct mbuf_t *tail, int num)
{
	struct sprd_hif *hif = sc2355_get_hif();
	struct sprd_work *misc_work;
	struct pop_work pop_work;
"""

POP_ALLOC_ANCHOR = """	misc_work = sprd_alloc_work(sizeof(struct pop_work));
	if (!misc_work) {
		/* Reclaim completed SDIO buffers even when work allocation fails.
"""

POP_ALLOC_PATCHED = """	/* NX302J-VERIFY: 故障注入。sprd_alloc_work() 只是 kzalloc(GFP_ATOMIC)，
	 * 没有固定池可以耗尽，所以「等它自己失败」不可控。这里提供一个模块参数，
	 * 强制让接下来 N 次分配返回 NULL，从而确定性地执行回收分支。
	 *   echo 20 > /sys/module/sprd_wlan_combo/parameters/nx302j_fail_pop
	 */
	if (nx302j_fail_pop > 0) {
		nx302j_fail_pop--;
		misc_work = NULL;
	} else {
		misc_work = sprd_alloc_work(sizeof(struct pop_work));
	}
	if (!misc_work) {
		/* NX302J-VERIFY: 只读计数，证明 wifi-completion 的回收分支被执行过。
		 * 每次失败都打印（这条路径本就罕见，不会造成噪声）。 */
		{
			static unsigned long nx302j_popfail_cnt;

			++nx302j_popfail_cnt;
			pr_info("NX302J-VERIFY: add_topop_list alloc failure cnt=%lu chn=%d num=%d (reclaimed)\\n",
				nx302j_popfail_cnt, chn, num);
		}
		/* Reclaim completed SDIO buffers even when work allocation fails.
"""

TARGETS = (
    ("sc2355/cmdevt.c", CMD_ANCHOR, CMD_PATCHED, "NX302J-VERIFY: xmit_data2cmd_wq"),
    ("sc2355/sdio.c", POP_ANCHOR, POP_PATCHED, "nx302j_fail_pop"),
    ("sc2355/sdio.c", POP_ALLOC_ANCHOR, POP_ALLOC_PATCHED,
     "NX302J-VERIFY: add_topop_list alloc failure"),
)


def apply(root: Path, revert: bool = False) -> int:
    for rel, anchor, patched, marker in TARGETS:
        path = root / rel
        if not path.is_file():
            print(f"  MISSING {rel}")
            return 1
        text = path.read_text(encoding="utf-8", errors="surrogateescape")

        if revert:
            if marker not in text:
                print(f"  skip   {rel}（未注入）")
                continue
            if patched not in text:
                print(f"  ERROR  {rel}：找到标记但结构不匹配，拒绝盲目回退")
                return 1
            path.write_text(text.replace(patched, anchor), encoding="utf-8",
                            errors="surrogateescape")
            print(f"  revert {rel}")
            continue

        if marker in text:
            print(f"  skip   {rel}（已注入）")
            continue
        if anchor not in text:
            print(f"  ERROR  {rel}：锚点不匹配，拒绝改写")
            return 1
        if text.count(anchor) != 1:
            print(f"  ERROR  {rel}：锚点出现 {text.count(anchor)} 次，不唯一")
            return 1
        path.write_text(text.replace(anchor, patched), encoding="utf-8",
                        errors="surrogateescape")
        print(f"  apply  {rel}")

    print("  done")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("apply", "revert"):
        print(__doc__)
        return 2
    root = Path(argv[2])
    if not root.is_dir():
        print(f"  不是目录: {root}")
        return 2
    return apply(root, revert=(argv[1] == "revert"))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
