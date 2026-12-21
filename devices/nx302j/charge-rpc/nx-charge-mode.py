"""NX302J early charger boot. The E5 power-key helpers are included at build time."""

def gate(args, online, keys, wait):
    if not charger_boot(args):
        return 'normal'
    if online() is not True:
        return 'no-supply'
    inputs, _ = keys()
    if not inputs:
        return 'no-key'
    return wait(inputs)


def main():
    # A bounded trial may never wait forever or re-arm a boot slot here.
    import signal
    def timeout(*_):
        # The upstream supply and input readers catch OSError (including
        # TimeoutError). Use a separate exception so the deadline survives.
        raise RuntimeError('trial charging window expired')
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(25)
    try:
        args = Path('/proc/cmdline').read_text() + ' ' + (SYS/'firmware/devicetree/base/chosen/bootargs').read_text()
        report('normal', gate(args, cable_online, input_devices, wait_for_power))
    except (OSError, RuntimeError, ValueError) as exc:
        print('NX charging window ended', exc, flush=True)
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    main()

