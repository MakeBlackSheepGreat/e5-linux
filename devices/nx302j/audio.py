"""Register the stock AW87xxx mixer controls on NX302J's UMP9620 codec.

NX302J's factory route selects aw87xxx_profile_switch_0 Receiver/Music.  The
UMP9620 driver contains the codec path, while the AW87xxx PA module exports the
control-registration helper.  Call it from the real codec probe and keep all
other driver behaviour unchanged.
"""
from pathlib import Path


RELATIVE = Path('sound/soc/sprd/unisoc/codec/ump9620/codec/sprd-codec.c')
MARKER = '/* NX302J: register the stock AW87xxx Receiver/Music controls. */'
LEGACY_MARKERS = (
    '/* P720S20: register the stock AW87xxx Receiver/Music controls. */',
)
DECLARATION = 'extern int aw87xxx_add_codec_controls(void *codec);'
CALL = 'ret = aw87xxx_add_codec_controls(codec);'
PROBE_ANCHOR = 'static int sprd_codec_soc_probe(struct snd_soc_component *codec)'
PROBE_END = '\n/* power down chip */'


def validate_source(text):
    """Return the source-coverage facts for an already patched codec probe."""
    if not isinstance(text, str):
        raise TypeError('codec source must be text')
    markers = tuple(marker for marker in (MARKER, *LEGACY_MARKERS) if marker in text)
    facts = {
        'marker': MARKER in text,
        'legacy_marker': any(marker in text for marker in LEGACY_MARKERS),
        'declaration': text.count(DECLARATION) == 1,
        'probe_anchor': text.count(PROBE_ANCHOR) == 1,
        'registration': text.count(CALL) == 1,
        'error_propagation': text.count('if (ret < 0)\n\t\treturn ret;') == 1,
    }
    problems = []
    if len(markers) != 1:
        problems.append('expected one NX302J/AW87xxx registration marker')
    for key in ('declaration', 'probe_anchor', 'registration', 'error_propagation'):
        if not facts[key]:
            problems.append('missing codec control ' + key)
    if facts['registration']:
        call = text.index(CALL)
        anchor = text.find(PROBE_ANCHOR)
        end = text.find(PROBE_END, anchor) if anchor >= 0 else -1
        if not (0 <= anchor < call < end):
            problems.append('AW87xxx control registration is outside codec probe')
    if problems:
        raise ValueError('Invalid NX302J codec control coverage: ' + '; '.join(problems))
    facts['covered'] = True
    return facts


def apply(kernel):
    """Patch the UMP9620 probe once; accept an existing CX60 marker as applied."""
    path = Path(kernel) / RELATIVE
    text = path.read_bytes().decode('utf-8').replace('\r\n', '\n')
    existing = [marker for marker in (MARKER, *LEGACY_MARKERS) if marker in text]
    if existing:
        validate_source(text)
        return False
    if DECLARATION in text or 'aw87xxx_add_codec_controls(codec)' in text:
        raise ValueError('Unexpected existing AW87xxx codec control registration')
    if text.count(PROBE_ANCHOR) != 1:
        raise ValueError('Unexpected UMP9620 codec probe')
    start = text.index(PROBE_ANCHOR)
    end = text.find(PROBE_END, start)
    if end < 0:
        raise ValueError('Unexpected UMP9620 codec probe completion')
    probe = text[start:end]
    if probe.count('\n\treturn 0;') != 1:
        raise ValueError('Unexpected codec probe completion')
    probe = probe.replace(
        '\n\treturn 0;',
        '\n\t' + MARKER + '\n'
        '\tret = aw87xxx_add_codec_controls(codec);\n'
        '\tif (ret < 0)\n\t\treturn ret;\n\n\treturn 0;',
        1,
    )
    updated = text[:start] + DECLARATION + '\n\n' + probe + text[end:]
    validate_source(updated)
    path.write_bytes(updated.encode('utf-8'))
    return True
