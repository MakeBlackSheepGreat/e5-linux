#!/usr/bin/ucode
'use strict';

// NX302J_USB_COMPAT_V3
// Read-only adapter and guarded role writer for the NX302J mu300-linux
// device-usb backend. The negotiated-link logic follows e5-linux usb-link.uc.

const fs = require('fs');

const SYS = '/sys';
const POLICY_GLOB = SYS + '/bus/platform/devices/*/usb_role_policy';
const ROLE_GLOB = SYS + '/class/usb_role/*/role';
const GADGETS = SYS + '/kernel/config/usb_gadget';
const UDCS = SYS + '/class/udc';
const USB_BUS = SYS + '/bus/usb/devices';
const ROLE_CLASS = SYS + '/class/usb_role';

const NET_MODES = ['ncm', 'ecm', 'rndis'];
const NET_CONFIG = [
    'CONFIG_USB_CONFIGFS_NCM=y',
    'CONFIG_USB_CONFIGFS_ECM=y',
    'CONFIG_USB_CONFIGFS_RNDIS=y'
];
const ROLE_POLICIES = ['auto', 'device', 'host'];
const CURRENT_ROLES = ['host', 'device', 'none'];
const ROLE_TARGETS = ['auto', 'device', 'host'];
const STANDARD_ROLE_TARGETS = ['device', 'host'];
const NET_POLICIES = ['ncm', 'ecm', 'rndis', 'none'];
const WRITE_BITS = 146; // 0222: require a real write mode bit, not root access alone

function readText(path) {
    if (!path)
        return '';
    try {
        let value = fs.readfile(path);
        return value == null ? '' : trim(value);
    }
    catch (error) {
        return '';
    }
}

function resolvePath(path) {
    try {
        return fs.realpath(path);
    }
    catch (error) {
        return null;
    }
}

function statMode(path) {
    try {
        let info = fs.stat(path);
        if (info != null && type(info.mode) == 'int')
            return info.mode;
    }
    catch (error) {
        // A missing or unreadable sysfs attribute is not writable.
    }
    return null;
}

function nodeWritable(path) {
    let mode = statMode(path);
    if (mode == null || (mode & WRITE_BITS) == 0)
        return false;
    try {
        return fs.access(path, 'w') === true;
    }
    catch (error) {
        return false;
    }
}

function findPaths(pattern) {
    try {
        return fs.glob(pattern) ?? [];
    }
    catch (error) {
        return [];
    }
}

function parent(path) {
    return replace(path, /\/[^/]+$/, '');
}

function name(path) {
    return replace(path, /^.*\//, '');
}

function readBaseline() {
    let input = '';
    try {
        input = fs.stdin.read('all') ?? '';
    }
    catch (error) {
        input = '';
    }
    input = trim(input);
    if (!length(input))
        return {};
    try {
        let value = json(input);
        return value != null && type(value) == 'object' ? value : {};
    }
    catch (error) {
        return {};
    }
}

function choice(value, allowed, fallback) {
    if (type(value) == 'string' && index(allowed, value) >= 0)
        return value;
    return fallback;
}

function flag(value, fallback) {
    if (value === 1 || value === true || value === '1')
        return 1;
    if (value === 0 || value === false || value === '0')
        return 0;
    return fallback;
}

function stringValue(value) {
    return type(value) == 'string' ? value : '';
}

function unavailable(name, error, control, status) {
    return {
        usable: false,
        name: name,
        control: control || '',
        status: status || '',
        control_real: '',
        status_real: '',
        current: '',
        allowed_current: [],
        supported: [],
        error: error
    };
}

function probePolicy(path) {
    if (!match(path, /^\/sys\/bus\/platform\/devices\/[^/]+\/usb_role_policy$/))
        return unavailable('unavailable', 'unexpected usb_role_policy path');
    if (index(name(parent(path)), 'typec') < 0)
        return unavailable('unavailable', 'usb_role_policy is not on a Type-C device');

    let status = parent(path) + '/usb_role';
    let controlReal = resolvePath(path);
    let statusReal = resolvePath(status);
    if (!controlReal || !statusReal)
        return unavailable('pmic-usb-role-policy', 'usb_role_policy pair is incomplete', path, status);
    if (!match(controlReal, /^\/sys\/devices\/.+\/usb_role_policy$/) ||
        !match(statusReal, /^\/sys\/devices\/.+\/usb_role$/) ||
        parent(controlReal) != parent(statusReal) ||
        index(name(parent(controlReal)), 'typec') < 0) {
        return unavailable('pmic-usb-role-policy', 'usb_role_policy pair escaped the Type-C sysfs node',
                           path, status);
    }

    let current = readText(path);
    let attached = readText(status);
    if (index(ROLE_POLICIES, current) < 0)
        return unavailable('pmic-usb-role-policy', 'usb_role_policy has an unsafe current value', path, status);
    if (index(CURRENT_ROLES, attached) < 0)
        return unavailable('pmic-usb-role-policy', 'usb_role has an unsafe current value', path, status);
    if (!nodeWritable(path))
        return unavailable('pmic-usb-role-policy', 'usb_role_policy is not writable', path, status);

    return {
        usable: true,
        name: 'pmic-usb-role-policy',
        control: path,
        status: status,
        control_real: controlReal,
        status_real: statusReal,
        current: current,
        allowed_current: ROLE_POLICIES,
        supported: ROLE_POLICIES,
        error: ''
    };
}

function probeStandardRole(path) {
    if (!match(path, /^\/sys\/class\/usb_role\/[^/]+\/role$/))
        return unavailable('unavailable', 'unexpected usb_role path');
    if (index(name(parent(path)), 'dwc3') < 0)
        return unavailable('unavailable', 'usb_role is not a DWC3 role switch');

    let resolved = resolvePath(path);
    if (!resolved || !match(resolved, /^\/sys\/devices\/.+\/role$/))
        return unavailable('dwc3-usb-role', 'usb_role escaped the devices sysfs tree', path, path);

    let current = readText(path);
    if (index(CURRENT_ROLES, current) < 0)
        return unavailable('dwc3-usb-role', 'usb_role has an unsafe current value', path, path);
    if (!nodeWritable(path))
        return unavailable('dwc3-usb-role', 'usb_role is not writable', path, path);

    return {
        usable: true,
        name: 'dwc3-usb-role',
        control: path,
        status: path,
        control_real: resolved,
        status_real: resolved,
        current: current,
        allowed_current: CURRENT_ROLES,
        supported: STANDARD_ROLE_TARGETS,
        error: ''
    };
}

function detectRoleBackend() {
    let policies = findPaths(POLICY_GLOB);
    if (length(policies)) {
        if (length(policies) > 1)
            return unavailable('unavailable', 'ambiguous usb_role_policy nodes');
        // A visible policy node owns role selection even when it is read-only.
        // Do not fall back to a raw DWC3 role node in that case.
        return probePolicy(policies[0]);
    }

    let roles = findPaths(ROLE_GLOB);
    if (length(roles)) {
        if (length(roles) > 1)
            return unavailable('unavailable', 'ambiguous usb_role nodes');
        return probeStandardRole(roles[0]);
    }

    return unavailable('unavailable', 'no USB role control node');
}

function kernelConfig() {
    let pipe = null;
    try {
        pipe = fs.popen('gzip -dc /proc/config.gz 2>/dev/null', 'r');
    }
    catch (error) {
        return '';
    }
    if (!pipe)
        return '';
    let output = '';
    try {
        output = pipe.read('all') ?? '';
    }
    catch (error) {
        output = '';
    }
    try {
        pipe.close();
    }
    catch (error) {
        // A read-only kernel-config probe must not break USB status.
    }
    return output;
}

function supportedNetModes(current) {
    let output = kernelConfig();
    let lines = [];
    let rawLines = split(output, '\n');
    for (let offset = 0; offset < length(rawLines); offset++)
        push(lines, trim(rawLines[offset]));
    let supported = [];
    for (let offset = 0; offset < length(NET_MODES); offset++) {
        if (index(lines, NET_CONFIG[offset]) >= 0)
            push(supported, NET_MODES[offset]);
    }
    if (length(supported))
        return supported;
    if (index(NET_MODES, current) >= 0)
        return [current];
    return [];
}

// e5-linux usb-link.uc: report only the negotiated device link or direct
// controller peers. A UDC maximum speed is a controller capability.
function whole(value, expression) {
    let matched = match(value, expression);
    return matched && matched[0] === '' + value ? matched : null;
}

function negotiatedMbps(speed) {
    if (speed === 'low-speed') return 1.5;
    if (speed === 'full-speed') return 12;
    if (speed === 'high-speed') return 480;
    if (speed === 'super-speed') return 5000;
    return null;
}

function linkState(role, roleFile) {
    let gadgets = GADGETS;
    let udcs = UDCS;
    let bus = USB_BUS;
    let roles = ROLE_CLASS;

    let bound = [];
    let gadgetPaths = findPaths(gadgets + '/*');
    for (let offset = 0; offset < length(gadgetPaths); offset++) {
        let gadget = gadgetPaths[offset];
        let id = readText(gadget + '/UDC');
        if (length(id) && !match(id, /[/\s]/) && index(bound, id) < 0)
            push(bound, id);
    }
    let controllers = findPaths(udcs + '/*');
    let udc = length(bound) == 1 ? udcs + '/' + bound[0] :
              length(bound) == 0 && length(controllers) == 1 ? controllers[0] : null;

    if (role === 'device') {
        if (!udc)
            return { state: 'unavailable', links: [] };
        let state = readText(udc + '/state');
        if (index(['not-attached', 'not attached'], state) >= 0)
            return { state: 'disconnected', links: [] };
        if (index(['attached', 'powered', 'default', 'addressed', 'configured', 'suspended'], state) < 0)
            return { state: 'unavailable', links: [] };
        let speed = readText(udc + '/current_speed');
        let mbps = negotiatedMbps(speed);
        if (mbps != null || speed === 'super-speed-plus')
            return { state: 'connected', links: [{ mbps: mbps, speed: speed }] };
        return { state: 'unavailable', links: [] };
    }

    if (role !== 'host')
        return { state: 'unavailable', links: [] };

    let controller = null;
    let resolved = resolvePath(roleFile);
    if (resolved && match(resolved, /\/usb_role_policy$/))
        controller = parent(resolved);
    else if (resolved && match(resolved, /\/[^/]+\/role$/))
        controller = parent(parent(resolved));
    if (!controller && udc) {
        let up = resolvePath(udc);
        if (up && match(up, /\/udc\/[^/]+$/))
            controller = parent(parent(up));
    }
    if (!controller) {
        let switches = findPaths(roles + '/*');
        if (length(switches) == 1) {
            let sp = resolvePath(switches[0]);
            if (sp && match(sp, /\/usb_role\/[^/]+$/))
                controller = parent(parent(sp));
        }
    }
    if (!controller)
        return { state: 'unavailable', links: [] };
    let roots = [];
    let rootPaths = findPaths(bus + '/usb*');
    for (let offset = 0; offset < length(rootPaths); offset++) {
        let root = rootPaths[offset];
        if (!whole(name(root), /^usb[0-9]+$/))
            continue;
        let path = resolvePath(root);
        if (path && index(path, controller + '/') == 0)
            push(roots, path);
    }
    if (!length(roots))
        return { state: 'unavailable', links: [] };
    let links = [];
    let seen = [];
    let peers = 0;
    let unknown = false;
    let entries = findPaths(bus + '/*');
    for (let offset = 0; offset < length(entries); offset++) {
        let entry = entries[offset];
        if (!whole(name(entry), /^[0-9]+-[0-9]+$/))
            continue;
        let path = resolvePath(entry);
        if (!path || index(roots, parent(path)) < 0)
            continue;
        peers++;
        let rate = readText(entry + '/speed');
        if (!whole(rate, /^[0-9]+(\.[0-9]+)?$/) || +rate <= 0 || +rate > 100000) {
            unknown = true;
            continue;
        }
        if (index(seen, +rate) >= 0)
            continue;
        push(seen, +rate);
        push(links, { mbps: +rate });
    }
    if (length(links))
        return { state: 'connected', links: links };
    return { state: peers || unknown ? 'unavailable' : 'disconnected', links: [] };
}

function hasRole(supported, value) {
    return index(supported, value) >= 0 ? 1 : 0;
}

function roleContract(backend) {
    let supported = backend.usable ? backend.supported : [];
    return {
        version: 1,
        backend: backend.usable ? backend.name : 'unavailable',
        control: backend.usable ? backend.control : '',
        control_real: backend.usable ? backend.control_real : '',
        status: backend.usable ? backend.status : '',
        supported: supported,
        roles: {
            auto: hasRole(supported, 'auto'),
            device: hasRole(supported, 'device'),
            host: hasRole(supported, 'host')
        },
        boot_auto: 0,
        ncm_priority: 1,
        readback: 1,
        rollback: 1,
        error: backend.error
    };
}

function writeControl(path, value) {
    let data = value + '\n';
    try {
        let written = fs.writefile(path, data);
        return written != null && written == length(data);
    }
    catch (error) {
        return false;
    }
}

function roleFailure(value, backend, message) {
    return {
        ok: 0,
        action: 'role',
        requested_role: value,
        role_backend: backend ? (backend.usable ? backend.name : 'unavailable') : 'unavailable',
        role_control: backend && backend.usable ? backend.control : '',
        role_probe_error: backend ? backend.error : '',
        error: message,
        write_attempted: 0,
        changed: 0,
        restored: 1,
        rolled_back: 0,
        rollback_failed: 0,
        readback: '',
        previous_value: ''
    };
}

function setRole(argv) {
    let value = stringValue(argv[1] ?? '');
    let auto = stringValue(argv[2] ?? '');

    if (length(argv) != 3)
        return roleFailure(value, null, 'Invalid USB role request');
    if (index(ROLE_TARGETS, value) < 0)
        return roleFailure(value, null, 'Invalid USB role');
    if (auto === '1')
        return roleFailure(value, null,
            'Invalid boot-auto value: boot-time USB role is disabled to preserve USB NCM SSH');
    if (auto !== '0')
        return roleFailure(value, null, 'Invalid boot-auto value');

    // Re-probe immediately before writing so capability and writability are
    // tied to the current sysfs state rather than a cached usb_get response.
    let backend = detectRoleBackend();
    if (!backend.usable)
        return roleFailure(value, backend, 'USB role control is unavailable');
    if (index(backend.supported, value) < 0)
        return roleFailure(value, backend, 'USB role is unavailable');

    let previous = readText(backend.control);
    if (index(backend.allowed_current, previous) < 0)
        return roleFailure(value, backend, 'Unsafe current USB role value');

    if (previous === value) {
        return {
            ok: 1,
            action: 'role',
            requested_role: value,
            role_backend: backend.name,
            role_control: backend.control,
            role_probe_error: '',
            error: '',
            write_attempted: 0,
            changed: 0,
            restored: 1,
            rolled_back: 0,
            rollback_failed: 0,
            readback: value,
            previous_value: previous
        };
    }

    let wrote = writeControl(backend.control, value);
    let readback = readText(backend.control);
    if (wrote && readback === value) {
        return {
            ok: 1,
            action: 'role',
            requested_role: value,
            role_backend: backend.name,
            role_control: backend.control,
            role_probe_error: '',
            error: '',
            write_attempted: 1,
            changed: 1,
            restored: 1,
            rolled_back: 0,
            rollback_failed: 0,
            readback: readback,
            previous_value: previous
        };
    }

    let message = wrote ? 'USB role readback mismatch' : 'USB role write failed';
    let rolledBack = 0;
    let rollbackFailed = 0;
    let restored = readback === previous ? 1 : 0;

    if (!restored) {
        let rollbackWrote = writeControl(backend.control, previous);
        let rollbackReadback = readText(backend.control);
        readback = rollbackReadback;
        if (rollbackWrote && rollbackReadback === previous) {
            restored = 1;
            rolledBack = 1;
        }
        else {
            restored = 0;
            rollbackFailed = 1;
            message += '; rollback failed';
        }
    }

    return {
        ok: 0,
        action: 'role',
        requested_role: value,
        role_backend: backend.name,
        role_control: backend.control,
        role_probe_error: '',
        error: message,
        write_attempted: 1,
        changed: 0,
        restored: restored,
        rolled_back: rolledBack,
        rollback_failed: rollbackFailed,
        readback: readback,
        previous_value: previous
    };
}

function usbState() {
    let base = readBaseline();
    let policyPaths = findPaths(POLICY_GLOB);
    let policyPath = length(policyPaths) == 1 ? policyPaths[0] : '';
    let backend = detectRoleBackend();
    let supported = backend.usable ? backend.supported : [];
    let pmicPolicy = policyPath ? readText(policyPath) : '';
    let pmicRole = policyPath ? readText(parent(policyPath) + '/usb_role') : '';

    let policy = choice(pmicPolicy, ROLE_POLICIES,
                        choice(base.policy, ROLE_POLICIES, 'auto'));
    let role = choice(pmicRole, CURRENT_ROLES,
                      choice(base.role, CURRENT_ROLES, 'none'));
    let netCurrent = stringValue(base.net_current);
    let netSupported = supportedNetModes(netCurrent);
    let netMode = choice(base.net_mode, NET_MODES, 'ncm');
    let netScope = choice(base.net_scope, ['once', 'permanent'], 'permanent');
    let netNext = choice(base.net_next, NET_POLICIES, 'ncm');
    let netPolicyError = flag(base.net_policy_error, 0);
    let rolePending = flag(base.role_pending, 0);
    let roleError = flag(base.role_error, 0);
    let pending = flag(base.pending, rolePending);
    let roleTarget = choice(base.role_target, ROLE_TARGETS, '');
    let requestedRole = choice(base.requested_role, ROLE_TARGETS, roleTarget);
    let lastError = stringValue(base.last_error);
    if (!length(lastError) && type(base.error) == 'string')
        lastError = base.error;
    if (!length(lastError) && roleError)
        lastError = 'USB role switch failed';

    let netBoot = {
        mode: netNext,
        error: netPolicyError ? 'USB network boot policy is inconsistent' : ''
    };
    if (base.net_boot != null && type(base.net_boot) == 'object') {
        netBoot.mode = choice(base.net_boot.mode, NET_MODES, netNext);
        if (type(base.net_boot.error) == 'string')
            netBoot.error = base.net_boot.error;
    }

    let linkPath = backend.usable ? backend.control : (policyPath || '');
    return {
        ok: flag(base.ok, 1),
        role: role,
        usb_link: linkState(role, linkPath),
        policy: policy,
        role_auto: flag(base.role_auto, 0),
        host_supported: hasRole(supported, 'host'),
        force_role_supported: 0,
        role_override: '',
        role_backend: backend.usable ? backend.name : 'unavailable',
        role_control: backend.usable ? backend.control : '',
        role_probe_error: backend.error,
        role_contract: roleContract(backend),
        role_supported: supported,
        role_target: roleTarget,
        role_pending: rolePending,
        role_error: roleError,
        net_mode: netMode,
        net_scope: netScope,
        net_auto: flag(base.net_auto, 0),
        net_available: length(netSupported) > 1 ? 1 : 0,
        net_current: netCurrent,
        net_next: netNext,
        net_policy_error: netPolicyError,
        net_supported: netSupported,
        net_boot: netBoot,
        lan_auto: flag(base.lan_auto, 0),
        pending: pending,
        requested_role: requestedRole,
        last_error: lastError
    };
}

let action = ARGV[0] ?? 'get';
if (action === 'set-role') {
    print(sprintf('%J\n', setRole(ARGV)));
}
else if (action === 'get' && length(ARGV) <= 1) {
    print(sprintf('%J\n', usbState()));
}
else {
    print(sprintf('%J\n', {
        ok: 0,
        error: 'Invalid usb-compat action'
    }));
}
