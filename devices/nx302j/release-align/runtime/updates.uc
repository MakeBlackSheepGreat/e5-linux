// NX302J_RELEASE_UPDATE_GUARD_V1
'use strict';
const fs = require('fs');

function whole(s, re) { let m = match(s, re); return m && m[0] === '' + s ? m : null; }

return function(ctx) {
const RUN = '/tmp/run/e5-infoscreen';
const JOB = '/usr/libexec/e5-infoscreen/update-job';
const TOOL = '/usr/libexec/e5-infoscreen/update';
const VF = '/usr/share/e5-infoscreen/VERSION';
const ADAPT = '/usr/share/e5-infoscreen/ADAPTATION';
const RELEASE = '/etc/e5/release.json';
const BACKUP = '/etc/e5-infoscreen/update-backup.tar.gz';
const UPSTREAM = '/usr/share/e5-infoscreen/updates.upstream.uc';
const EXPECTED_ADAPTATION = 'nx302j-mobile-v1';
let service = null;

function version_ok(value) {
	return type(value) == 'string' && whole(value, /^[0-9]+(\.[0-9]+)*$/) != null;
}

function read_text(path) {
	try { return ctx.read_trim(path); } catch (e) { return null; }
}

function latest_snapshot() {
	let latest = null, error = null;
	let raw = read_text(`${RUN}/latest.json`);
	if (raw != null) {
		try {
			let parsed = json(raw);
			if (parsed != null && type(parsed) == 'object' && version_ok(parsed.version))
				latest = parsed;
			else
				error = 'latest_invalid';
		} catch (e) { error = 'latest_invalid'; }
	}
	return { latest, latest_error: error };
}

function preflight() {
	if (fs.stat(JOB) == null || fs.stat(TOOL) == null)
		return { ok: false, error: 'update_component_missing' };
	let current = read_text(VF);
	if (!version_ok(current))
		return { ok: false, error: 'update_version_invalid' };
	let adaptation = read_text(ADAPT);
	if (adaptation != EXPECTED_ADAPTATION)
		return { ok: false, error: 'update_adaptation_invalid' };
	let release = null;
	try { release = json(read_text(RELEASE) ?? 'null'); } catch (e) {}
	if (release == null || type(release) != 'object')
		return { ok: false, error: 'release_identity_missing' };
	if (release.format != 1 || release.profile != 'nx302j' ||
	    type(release.image_version) != 'string' ||
	    type(release.kernel_release) != 'string' ||
	    index(release.image_version, 'nx302j-') != 0 ||
	    index(release.kernel_release, '-nx302j-') < 0)
		return { ok: false, error: 'release_identity_invalid' };
	let uci = null;
	try { uci = ctx.uci(); } catch (e) {}
	let source = uci ? uci.get('e5-infoscreen', 'main', 'update_url') : null;
	source = source == null ? '' : trim('' + source);
	if (!source)
		return { ok: false, error: 'update_source_missing' };
	/*
	 * ucode treats \s as a literal 's' inside this expression; use the
	 * explicit printable-ASCII range so HTTPS paths containing 's' (including
	 * latest.json) remain valid while whitespace is still rejected.
	 */
	if (whole(source, /^https:\/\/[A-Za-z0-9.-]+(:[0-9]+)?\/[!-~]*$/) == null)
		return { ok: false, error: 'update_source_invalid' };
	return { ok: true, error: null };
}

function degraded(error) {
	let current = read_text(VF);
	if (!version_ok(current)) current = null;
	let snapshot = latest_snapshot();
	let checked = +(read_text(`${RUN}/update-checked-at`) ?? 0);
	return {
		supported: false,
		component_error: error,
		current,
		latest: snapshot.latest,
		latest_error: snapshot.latest_error,
		available: false,
		incompatible: snapshot.latest != null &&
			snapshot.latest.adaptation != EXPECTED_ADAPTATION,
		busy: false,
		checking: false,
		checked_at: checked,
		deferred: false,
		deferred_until: null,
		error,
		action: null,
		result: null,
		backup: fs.stat(BACKUP) != null
	};
}

function engine() {
	if (service == null) {
		let factory = loadfile(UPSTREAM, { raw_mode: true });
		service = factory()(ctx);
	}
	return service;
}

function map_error(error, check_only) {
	if (error == null || error == '') return null;
	let text = '' + error;
	if (check_only) return 'update_start_failed';
	if (match(text, /already running/i)) return 'update_busy';
	if (match(text, /release has changed/i)) return 'release_changed';
	if (match(text, /No update backup/i)) return 'no_update_backup';
	if (match(text, /Unknown update action/i)) return 'unknown_action';
	return 'update_start_failed';
}

return {
	state: function() {
		let gate = preflight();
		if (!gate.ok) return degraded(gate.error);
		try {
			let s = engine().state();
			s.supported = true;
			s.component_error = null;
			return s;
		} catch (e) {
			return degraded('update_status_failed');
		}
	},
	start: function(action, version) {
		let gate = preflight();
		if (!gate.ok) return gate.error;
		if (action != 'check' && action != 'apply' && action != 'rollback')
			return 'unknown_action';
		let current = null;
		try { current = engine().state(); } catch (e) {
			return 'update_status_failed';
		}
		if (current.busy || current.checking) return 'update_busy';
		try {
			if (action == 'check')
				return map_error(engine().start('check'), true);
			return map_error(engine().start(action, version), false);
		} catch (e) {
			return 'update_start_failed';
		}
	},
	auto_check: function() {
		let gate = preflight();
		if (!gate.ok) return degraded(gate.error);
		try { return engine().auto_check(); } catch (e) {
			return degraded('update_status_failed');
		}
	},
	defer: function(version) {
		let gate = preflight();
		if (!gate.ok) return gate.error;
		try { return map_error(engine().defer(version), false); } catch (e) {
			return 'update_start_failed';
		}
	}
};
};
