"""Patch the AW87xxx DAPM callback selected by NX302J's stock sound DT."""
from pathlib import Path
import re

RELATIVE = Path('sound/soc/sprd/unisoc/machine/sprd-asoc-card-utils-hook.c')
MARKER = '/* NX302J: extral-iic-pa=2 routes Speaker through AW87xxx profile control. */'
HOOK = 'static int hook_general_spk(int id, int on)'
AW_HOOK = 'static int hook_general_spk_for_aw87xxx(int id, int on)'
SET_DECL = 'extern int aw87xxx_set_profile(int dev_index, char *profile);'
SHOW_DECL = 'extern char *aw87xxx_show_current_profile(int dev_index);'


def _function_span(text, signature):
    if text.count(signature) != 1:
        raise ValueError('Expected exactly one ' + signature)
    start = text.index(signature)
    body_start = text.find('{', start)
    if body_start < 0:
        raise ValueError('Missing function body for ' + signature)
    depth = 0
    for index in range(body_start, len(text)):
        if text[index] == '{':
            depth += 1
        elif text[index] == '}':
            depth -= 1
            if depth == 0:
                return body_start, index + 1
    raise ValueError('Unterminated function body for ' + signature)


def validate_source(text):
    if not isinstance(text, str):
        raise TypeError('DAPM hook source must be text')
    start, end = _function_span(text, HOOK)
    body = text[start:end]
    aw_start, aw_end = _function_span(text, AW_HOOK)
    aw_body = text[aw_start:aw_end]
    ext_start = text.index('static struct sprd_asoc_ext_hook_map ext_hook_arr[]')
    ext_end = text.index('\n};', ext_start) + 3
    hook_table = text[ext_start:ext_end]
    parse_start, parse_end = _function_span(text, 'static int sprd_asoc_card_parse_hook(')
    parser = text[parse_start:parse_end]
    facts = {
        'marker': MARKER in body,
        'declarations_unique': text.count(SET_DECL) == 1 and text.count(SHOW_DECL) == 1,
        'declarations_visible': 0 <= text.find(SET_DECL) < start and 0 <= text.find(SHOW_DECL) < start,
        'selected_hook_profile_read': 'aw87xxx_show_current_profile(0)' in body,
        'receiver_profile_preserved': 'on && profile && strcmp(profile, "Off")' in body,
        'selected_hook_profile_write': 'aw87xxx_set_profile(0, on ? "Music" : "Off")' in body,
        'selected_hook_error_propagation': 'return ret < 0 ? ret : HOOK_OK;' in body,
        # Pinned linux-lts-e5 selects Music (index 0) for on, Off (1) otherwise.
        'index1_helper_unchanged': bool(re.search(
            r'if\s*\(on\)\s*ret = aw87xxx_set_profile\(0, aw_profile\[0\]\);\s*'
            r'else\s*ret = aw87xxx_set_profile\(0, aw_profile\[1\]\);', aw_body
        )) and 'static char *aw_profile[]={"Music","Off"};' in text,
        'hook_table_preserved': '"general_speaker", hook_general_spk, EN_LEVEL' in hook_table and '"hook_general_spk_for_aw87xxx", hook_general_spk_for_aw87xxx' in hook_table,
        'stock_dt_extral_pa_mapping_preserved': 'extral_iic_pa_en = extral_iic_pa;' in parser and 'ext_hook_arr[BOARD_FUNC_SPK].hook' in parser and 'return 0;' in parser,
    }
    problems = [key for key, ok in facts.items() if not ok]
    if problems:
        raise ValueError('Invalid NX302J DAPM hook coverage: ' + ', '.join(problems))
    facts['covered'] = True
    return facts


def apply(kernel):
    """Patch index 0 while retaining upstream index 1 and DT hook mapping."""
    path = Path(kernel) / RELATIVE
    text = path.read_bytes().decode('utf-8').replace('\r\n', '\n')
    start, end = _function_span(text, HOOK)
    body = text[start:end]
    if MARKER in body:
        validate_source(text)
        return False
    if text.count(SET_DECL) != 1:
        raise ValueError('Expected the upstream AW87xxx profile declaration exactly once')
    if text.count(SHOW_DECL) > 1:
        raise ValueError('Duplicate AW87xxx current-profile declaration')
    # The pinned source declares set_profile after hook_general_spk.
    text = text.replace(SET_DECL, '').replace(SHOW_DECL, '')
    text = text.replace(HOOK, SET_DECL + '\n' + SHOW_DECL + '\n' + HOOK, 1)
    start, end = _function_span(text, HOOK)
    body = text[start:end]
    local_match = re.search(r'^[ \t]*int gpio, mode;', body, re.MULTILINE)
    if not local_match or len(re.findall(r'^[ \t]*int gpio, mode;', body, re.MULTILINE)) != 1:
        raise ValueError('Unexpected selected hook local declarations')
    indent = local_match.group(0)[:len(local_match.group(0)) - len(local_match.group(0).lstrip())]
    branch = (local_match.group(0) + '\n' + indent + 'char *profile;' + '\n' + indent + 'int ret;' + '\n' +
              indent + MARKER + '\n' + indent + 'if (extral_iic_pa_en == 2) {' + '\n' +
              indent + '\tprofile = aw87xxx_show_current_profile(0);' + '\n' +
              indent + '\tif (on && profile && strcmp(profile, "Off"))' + '\n' +
              indent + '\t\treturn HOOK_OK;' + '\n' +
              indent + '\tret = aw87xxx_set_profile(0, on ? "Music" : "Off");' + '\n' +
              indent + '\treturn ret < 0 ? ret : HOOK_OK;' + '\n' + indent + '}')
    patched_body = body[:local_match.start()] + branch + body[local_match.end():]
    text = text[:start] + patched_body + text[end:]
    validate_source(text)
    path.write_bytes(text.encode('utf-8'))
    return True

