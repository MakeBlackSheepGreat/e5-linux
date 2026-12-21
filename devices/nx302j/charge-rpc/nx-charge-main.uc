'use strict';
import { controller } from '/usr/libexec/e5-charge-core.uc';

// CLI adapter for the single native controller in e5-charge-core.uc.
// The native /usr/libexec/e5-charge daemon imports the same controller with
// no arguments; only RPC/UI invocations select one of the commands below.
if (length(ARGV) &&
    index(['get', 'apply', 'configure', 'set', 'pause', 'resume', 'full_once'], ARGV[0]) >= 0) {
    let ctl = controller();
    try {
        let action = ARGV[0], state;
        if (action == 'get') state = ctl.get();
        else if (action == 'apply') state = ctl.apply();
        else if (action == 'configure') state = ctl.configure(ARGV);
        else if (action == 'set') state = ctl.setValue(ARGV[1], ARGV[2]);
        else if (action == 'pause') state = ctl.pause();
        else if (action == 'resume') state = ctl.resume();
        else if (action == 'full_once') state = ctl.fullOnce();
        else die('charge_invalid');
        print(sprintf('%J\n', state));
    } catch (e) {
        let error = match('' + (e?.message || e), /charge_[a-z_]+/)?.[0] || 'charge_unavailable';
        print(sprintf('%J\n', {ok: false, error, saved: ctl.saved()}));
    }
}
