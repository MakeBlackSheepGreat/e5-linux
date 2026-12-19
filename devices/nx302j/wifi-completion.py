#!/usr/bin/env python3
"""NX302J: do not lose a completed SC2355 SDIO buffer when work allocation fails.

devices/common/wifi-completion.py is the E5's version.  The defect is the same in
this tree, but the source text differs in one word, so the E5 script's exact
anchor does not match here:

    E5 tree                              this tree
    ---------------------------------    ---------------------------------
    wl_err("%s out of memory\n", ...)    pr_err("%s out of memory\n", ...)

Everything else lines up, checked against this tree:

  * sc2355_add_topop_list()            sdio.c:921   (unique)
  * pop_work.head = (void *)head;      sdio.c:929   (unique)
  * struct pop_work { chn; head; tail; num; }   tx.h:257
  * sc2355_handle_pop_list(void *)     sdio.c:886   -- defined *before* the
                                        caller, so no forward declaration is
                                        needed and the call links as-is

The defect: sc2355_add_topop_list() is the bus's pop_link callback.  By the time
it runs the HIF has already finished with the list, and this call is the list's
only completion.  Returning -1 on a failed sprd_alloc_work() drops that
completion, so the buffer pool shrinks by the whole list on every allocation
failure until TX stalls.  Reclaiming in place is safe here: the path takes
spinlocks and frees skbs, it issues no firmware command.
"""
from pathlib import Path


MARKER = 'Reclaim completed SDIO buffers even when work allocation fails.'

OLD = '''\tif (!misc_work) {
\t\tpr_err("%s out of memory\\n", __func__);
\t\treturn -1;
\t}'''

NEW = '''\tif (!misc_work) {
\t\t/* Reclaim completed SDIO buffers even when work allocation fails.
\t\t * The bus has already finished with this list. Returning an error
\t\t * here loses its only completion, eventually exhausting the pool.
\t\t * This reclaim path uses spinlocks and frees, not firmware commands.
\t\t */
\t\tsc2355_handle_pop_list(&pop_work);
\t\treturn 0;
\t}'''

LAYOUTS = ('drivers/unisoc_platform/sprd_wlan_combo/sc2355/sdio.c',
           'sc2355/sdio.c')


def source(root):
    root = Path(root)
    for relative in LAYOUTS:
        candidate = root / relative
        if candidate.is_file():
            return candidate
    raise ValueError('sc2355/sdio.c not found under ' + str(root))


def apply(root):
    path = source(root)
    text = path.read_text(encoding='utf-8')
    start = text.index('int sc2355_add_topop_list(')
    end = text.index('\n}', start) + 2
    body = text[start:end]
    if MARKER in body:
        if NEW not in body or OLD in body:
            raise ValueError('Partial SC2355 SDIO completion fix')
        return
    if body.count(OLD) != 1 or 'pop_work.head = (void *)head;' not in body:
        raise ValueError('Unexpected SC2355 SDIO completion source')
    if 'void sc2355_handle_pop_list(void *data)' not in text[:start]:
        raise ValueError('sc2355_handle_pop_list is not defined before its caller')
    body = body.replace(OLD, NEW, 1)
    path.write_text(text[:start] + body + text[end:], encoding='utf-8')


if __name__ == '__main__':
    import sys
    apply(sys.argv[1])
