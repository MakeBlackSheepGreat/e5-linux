'use strict';
'require view';
'require rpc';
'require ui';

var callStatus = rpc.declare({
	object: 'nxboot',
	method: 'status',
	nobatch: true
});
var callAct = rpc.declare({
	object: 'nxboot',
	method: 'act',
	params: [ 'op', 'confirm' ],
	nobatch: true
});

var LINUX_HEX = '5f61000042434142010200002f009e00000000000000000000000000fea6e768';
var LINUX_CONSUMED_HEX = '5f61000042434142010200001f009e000000000000000000000000001de3ff99';
var LINUX_LEGACY_HEX = '5f61000042434142010200002f001e000000000000000000000000001c4994eb';
var LINUX_LEGACY_CONSUMED_HEX = '5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a';
var ANDROID_HEX = '5f62000042434142010200001e009f0000000000000000000000000039be0c19';
var ANDROID_CONSUMED_HEX = '5f62000042434142010200001e008f000000000000000000000000005582be7f';
var ANDROID_LEGACY_HEX = '5f62000042434142010200009e009f00000000000000000000000000cd53f145';

var CSS = `
.nxboot{max-width:980px}
.nxboot-card{margin-bottom:18px}
.nxboot-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap}
.nxboot-title{margin:0 0 5px;font-size:1.2rem}
.nxboot-note{margin:0;color:var(--text-muted,var(--text-light,#666));line-height:1.7}
.nxboot-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 22px;margin-top:16px}
.nxboot-row{display:flex;justify-content:space-between;gap:18px;padding:9px 0;border-bottom:1px solid var(--hairline,var(--border,#e4e6e8))}
.nxboot-row:last-child{border-bottom:0}
.nxboot-key{color:var(--text-muted,var(--text-light,#666))}
.nxboot-value{text-align:right;font-weight:600;overflow-wrap:anywhere}
.nxboot-code{font-family:monospace;font-size:.78rem}
.nxboot-actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.nxboot-btn{min-height:38px}
.nxboot-status{display:inline-flex;align-items:center;gap:7px;font-weight:650;color:var(--success,#248a4a)}
.nxboot-status::before{content:'';width:8px;height:8px;border-radius:50%;background:currentColor}
.nxboot-status[data-state=warning]{color:var(--warning,#b06d00)}
.nxboot-status[data-state=error]{color:var(--danger,#c13d3d)}
.nxboot-alert{margin-top:14px;padding:12px 14px;border-radius:8px;line-height:1.65;background:color-mix(in oklab,var(--warning,#d18b00) 10%,transparent);border:1px solid color-mix(in oklab,var(--warning,#d18b00) 34%,transparent)}
.nxboot-alert[data-state=error]{background:color-mix(in oklab,var(--danger,#c13d3d) 9%,transparent);border-color:color-mix(in oklab,var(--danger,#c13d3d) 32%,transparent)}
.nxboot-alert[hidden]{display:none}
.nxboot-facts{margin:14px 0 0;padding-left:22px;line-height:1.8;color:var(--text-muted,var(--text-light,#666))}
.nxboot-facts strong{color:var(--text,var(--text-color-high,#222))}
@media(max-width:700px){.nxboot-grid{grid-template-columns:1fr}.nxboot-actions .nxboot-btn{width:100%}}
`;

function statusProblem(data) {
	if (!data || typeof data !== 'object')
		return '启动状态为空或格式无效';
	if (data.ok !== 1)
		return (data.detail || data.error || '启动状态读取失败');
	if (data.helper_schema !== 'nx302j-boot-helper-v1' || data.profile !== 'nx302j')
		return '启动状态合同不匹配，已禁用写操作';
	if (data.linux_slot !== 'a' || data.android_slot !== 'b')
		return '槽位合同不匹配：要求 Linux A、Android B';
	if (!(data.linux_successful === false) ||
	    !(data.android_b_preserved === true) ||
	    !(data.bounded_trial_required === true) ||
	    data.automatic_return !== false ||
	    data.reboot_scheduled !== false)
		return '安全状态字段异常，已禁用写操作';
	if ((data.default === 'openwrt' && data.default_intent !== 'linux') ||
	    (data.default === 'android' && data.default_intent !== 'android') ||
	    (data.default !== 'openwrt' && data.default !== 'android'))
		return '默认意图与启动目标不一致';
	if (data.next_boot !== 'openwrt' && data.next_boot !== 'android')
		return '下次启动目标无效';
	if (data.control_hex === LINUX_HEX ||
	    data.control_hex === LINUX_LEGACY_HEX) {
		if (data.next_boot !== 'openwrt' || data.warning !== 'none')
			return '固定 Linux A 控制记录与启动状态不一致';
	}
	else if (data.control_hex === LINUX_CONSUMED_HEX ||
	         data.control_hex === LINUX_LEGACY_CONSUMED_HEX) {
		if (data.next_boot !== 'android' || data.warning !== 'linux_trial_consumed')
			return 'Linux A 消耗记录与启动状态不一致';
	}
	else if (data.control_hex === ANDROID_HEX ||
	         data.control_hex === ANDROID_CONSUMED_HEX) {
		if (data.next_boot !== 'android' || data.warning !== 'none')
			return '固定 Android B 控制记录与启动状态不一致';
	}
	else if (data.control_hex === ANDROID_LEGACY_HEX) {
		if (data.next_boot !== 'android' ||
		    data.warning !== 'legacy_android_a_success_bit')
			return '历史 Android 控制记录与警告不一致';
	}
	else {
		return '控制记录不属于 NX302J 固定模板';
	}
	if (typeof data.pending_android_once !== 'boolean')
		return 'Android 单次请求状态无效';
	if (data.pending_android_once) {
		var androidControl = data.control_hex === ANDROID_HEX ||
			data.control_hex === ANDROID_CONSUMED_HEX ||
			data.control_hex === ANDROID_LEGACY_HEX;
		if (data.default !== 'openwrt' ||
		    data.default_intent !== 'linux' ||
		    data.next_boot !== 'android' ||
		    !androidControl ||
		    data.return_contract !== 'android_handoff_required')
			return 'Android 单次请求缺少 Android 侧交接合同';
	}
	else if (data.return_contract !== 'not_applicable') {
		return '无单次请求时返回合同异常';
	}
	if (data.android_once_upstream_equivalent !== 'android_switch')
		return 'Android 单次请求的上游等价操作异常';
	if (!data.capabilities || typeof data.capabilities !== 'object')
		return '启动能力声明缺失';
	var capabilities = data.capabilities;
	if (capabilities.default_openwrt !== true ||
	    capabilities.android_switch !== true ||
	    capabilities.android_once_handoff !== true ||
	    capabilities.rearm !== true ||
	    capabilities.auto_default !== true ||
	    capabilities.android_once_automatic_return !== false ||
	    capabilities.reboot_scheduling !== false ||
	    capabilities.linux_success_marking !== false)
		return '启动能力声明包含不安全行为';
	var expectedReboot = data.pending_android_once === true ||
		(data.next_boot === 'openwrt' && data.default === 'android') ||
		(data.next_boot === 'android' && data.default === 'openwrt');
	if (typeof data.reboot_required !== 'boolean' ||
	    data.reboot_required !== expectedReboot)
		return '重启需求状态不一致';
	return null;
}

function writeAllowed(op, data, problem) {
	if (problem || statusProblem(data))
		return false;
	if (op === 'default_openwrt')
		return true;
	if (op === 'android_once')
		return data.pending_android_once === false &&
		       data.default === 'openwrt';
	if (op === 'android_switch')
		return true;
	return false;
}

function actionProblem(op, reply) {
	if (!reply || typeof reply !== 'object')
		return '启动操作回复为空或格式无效';
	if (reply.ok !== 1)
		return reply.detail || reply.error || '启动操作失败';
	if (reply.helper_schema !== 'nx302j-boot-helper-v1')
		return '启动操作合同不匹配';
	if (reply.linux_slot !== 'a' || reply.android_slot !== 'b')
		return '槽位合同不匹配：要求 Linux A、Android B';
	if (!(reply.linux_successful === false) ||
	    !(reply.android_b_preserved === true) ||
	    !(reply.bounded_trial_required === true) ||
	    !(reply.automatic_return === false) ||
	    !(reply.reboot_scheduled === false))
		return '启动操作包含不安全的状态声明';
	if (reply.op !== op)
		return '启动操作名称与请求不一致';
	if (typeof reply.reboot_required !== 'boolean')
		return '启动操作的重启需求字段无效';
	if (op === 'default_openwrt') {
		if (reply.upstream_operation !== 'linux' ||
		    reply.persistent_default !== 'openwrt' ||
		    reply.next_boot !== 'openwrt' ||
		    reply.reboot_required !== false)
			return '默认 OpenWrt 操作合同不一致';
	}
	else if (op === 'android_switch') {
		if (reply.upstream_operation !== 'android' ||
		    reply.persistent_default !== 'android' ||
		    reply.next_boot !== 'android' ||
		    reply.reboot_required !== true)
			return '默认 Android 操作合同不一致';
	}
	else if (op === 'android_once') {
		if (reply.upstream_operation !== 'android' ||
		    reply.persistent_default !== 'openwrt' ||
		    reply.next_boot !== 'android' ||
		    reply.one_shot !== true ||
		    reply.return_contract !== 'android_handoff_required' ||
		    reply.upstream_equivalent !== 'android_switch' ||
		    reply.reboot_required !== true)
			return 'Android 单次请求操作合同不一致';
	}
	else {
		return '未知启动操作';
	}
	return null;
}

function labelDefault(value) {
	return value === 'openwrt' || value === 'linux' ? 'OpenWrt' :
	       value === 'android' ? 'Android' : '未知';
}

function labelWarning(value) {
	return ({
		none: '无',
		linux_trial_consumed: 'Linux A 有界尝试已消耗，当前回退到 Android B',
		legacy_android_a_success_bit: '检测到历史 Android A 成功位模板',
		unexpected_control: '控制记录不属于 NX302J 安全模板'
	})[value] || ('未知警告：' + (value || '空'));
}

return view.extend({
	statusProblem: statusProblem,
	writeAllowed: writeAllowed,
	actionProblem: actionProblem,
	labelDefault: labelDefault,

	render: function() {
		var self = this;
		var root = E('div', { class: 'nxboot' }, [
			E('style', {}, CSS),
			E('section', { class: 'cbi-section nxboot-card' }, [
				E('div', { class: 'nxboot-head' }, [
					E('div', {}, [
						E('h2', { class: 'nxboot-title' }, '启动切换'),
						E('p', { class: 'nxboot-note' }, '固定使用 Linux A 与 Android B。Linux A 始终 successful=0，Android B 保留为回退系统。')
					]),
					E('span', { class: 'nxboot-status', 'data-state': 'warning', id: 'nxboot-state' }, '正在读取状态')
				]),
				E('div', { class: 'nxboot-alert', id: 'nxboot-alert', hidden: true }),
				E('div', { class: 'nxboot-grid' }, [
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, '默认启动意图'), E('span', { class: 'nxboot-value', id: 'nxboot-default' }, '--') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, '下次启动目标'), E('span', { class: 'nxboot-value', id: 'nxboot-next' }, '--') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, 'Android B 保留'), E('span', { class: 'nxboot-value', id: 'nxboot-android-b' }, '--') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, 'Linux A'), E('span', { class: 'nxboot-value' }, 'successful=0 · 有界试启动') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, '自动返回'), E('span', { class: 'nxboot-value', id: 'nxboot-return' }, '不支持自动返回') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, '自动重启'), E('span', { class: 'nxboot-value' }, 'reboot_scheduled=false') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, 'Android 单次请求'), E('span', { class: 'nxboot-value', id: 'nxboot-pending' }, '--') ]),
					E('div', { class: 'nxboot-row' }, [ E('span', { class: 'nxboot-key' }, '状态警告'), E('span', { class: 'nxboot-value', id: 'nxboot-warning' }, '--') ])
				]),
				E('div', { class: 'nxboot-row' }, [
					E('span', { class: 'nxboot-key' }, '固定控制记录'),
					E('code', { class: 'nxboot-value nxboot-code', id: 'nxboot-hex' }, '--')
				])
			]),
			E('section', { class: 'cbi-section nxboot-card' }, [
				E('h3', {}, '启动操作'),
				E('p', { class: 'nxboot-note' }, '所有写操作都需要二次确认。界面只保存启动目标，不会自动重启；请由你决定是否以及何时重启。'),
				E('div', { class: 'nxboot-actions' }, [
					E('button', { type: 'button', class: 'btn cbi-button cbi-button-apply nxboot-btn', id: 'nxboot-default-btn' }, '默认启动 OpenWrt'),
					E('button', { type: 'button', class: 'btn cbi-button nxboot-btn', id: 'nxboot-once-btn' }, '下一次启动 Android'),
					E('button', { type: 'button', class: 'btn cbi-button cbi-button-reset nxboot-btn', id: 'nxboot-switch-btn' }, '切换默认启动为 Android'),
					E('button', { type: 'button', class: 'btn cbi-button nxboot-btn', id: 'nxboot-refresh-btn' }, '刷新状态')
				]),
				E('ul', { class: 'nxboot-facts' }, [
					E('li', {}, [ E('strong', {}, '单次 Android：'), '保留 OpenWrt 默认意图，但需要 Android 侧交接。进入 Android 后不会自动返回 OpenWrt。' ]),
					E('li', {}, [ E('strong', {}, '默认 OpenWrt：'), '设置 Linux A 下一次有界试启动；成功后仍不把 successful 标为 1。' ]),
					E('li', {}, [ E('strong', {}, '失败回退：'), 'Android B 保留，Linux 启动失败时仍可回到 Android。' ])
				])
			])
		]);

		this.root = root;
		this.state = null;
		this.loading = true;
		this.problem = null;
		this.busy = false;
		this.disposed = false;

		function node(id) {
			return root.querySelector('#nxboot-' + id);
		}

		function setAlert(message, state) {
			var alert = node('alert');
			alert.hidden = !message;
			alert.setAttribute('data-state', state || 'warning');
			alert.textContent = message || '';
		}

		function paint() {
			var data = self.state || {};
			var loading = self.loading && !self.state;
			var problem = loading ? '正在读取启动状态' :
				(self.problem || statusProblem(data));
			var safe = !problem;
			node('state').textContent = self.busy ? '正在写入' :
				loading ? '正在读取状态' :
				safe ? (data.pending_android_once ? '等待 Android 交接' : '状态安全') : '合同异常';
			node('state').setAttribute('data-state',
				loading ? 'warning' :
				safe ? (data.pending_android_once ? 'warning' : 'ok') : 'error');
			node('default').textContent = labelDefault(data.default_intent);
			node('next').textContent = labelDefault(data.next_boot);
			node('android-b').textContent = data.android_b_preserved === true ? '是' : '未确认';
			node('return').textContent = data.pending_android_once ?
				'需 Android 侧交接，不会自动返回 OpenWrt' :
				'不支持自动返回';
			node('pending').textContent = data.pending_android_once ? '是' : '否';
			node('warning').textContent = labelWarning(data.warning);
			node('hex').textContent = data.control_hex || '--';
			node('default-btn').disabled = self.busy ||
				!writeAllowed('default_openwrt', data, problem);
			node('once-btn').disabled = self.busy ||
				!writeAllowed('android_once', data, problem);
			node('switch-btn').disabled = self.busy ||
				!writeAllowed('android_switch', data, problem);
			node('refresh-btn').disabled = self.busy;
			if (loading) {
				setAlert('');
			}
			else if (problem) {
				setAlert('启动状态合同异常，已禁用全部写操作：' + problem, 'error');
			}
			else if (data.pending_android_once) {
				setAlert('存在待执行的 Android 单次请求。进入 Android 后不会自动返回 OpenWrt；可等待 Android 侧交接，或选择“默认启动 OpenWrt”取消本次单次请求并重新武装 Linux A。', 'warning');
			}
			else {
				setAlert('');
			}
		}

		function refresh() {
			if (self.busy || self.disposed)
				return Promise.resolve();
			node('refresh-btn').disabled = true;
			return Promise.resolve(callStatus()).then(function(data) {
				if (self.disposed)
					return;
				self.loading = false;
				self.state = data;
				self.problem = statusProblem(data);
				paint();
			}, function(error) {
				if (self.disposed)
					return;
				self.loading = false;
				self.state = null;
				self.problem = error && (error.message || error) ||
					'无法读取启动状态';
				paint();
			});
		}

		function act(op, prompt, success) {
			var problem = statusProblem(self.state);
			if (self.busy || !writeAllowed(op, self.state, problem))
				return Promise.resolve();
			if (!window.confirm(prompt))
				return Promise.resolve();
			self.busy = true;
			setAlert('');
			paint();
			return Promise.resolve(callAct(op, true)).then(function(reply) {
				var replyError = actionProblem(op, reply);
				if (replyError)
					throw new Error(replyError);
				self.busy = false;
				return refresh().then(function() {
					if (self.disposed)
						return;
					if (self.problem) {
						setAlert(success + ' 已返回成功，但重新读取状态失败：' +
							self.problem + '。请手动刷新并确认当前状态。', 'warning');
					}
					else {
						setAlert(success + ' 界面没有安排自动重启。请由你决定是否以及何时重启。', 'ok');
					}
				});
			}).catch(function(error) {
				if (self.disposed)
					return;
				self.busy = false;
				paint();
				var message = error && (error.message || error) || '未知错误';
				return Promise.resolve(refresh()).then(function() {
					if (self.disposed)
						return;
					var detail = self.problem ?
						'状态重新读取失败：' + self.problem :
						'已重新读取当前启动状态';
					setAlert('操作失败：' + message + '。' + detail + '。', 'error');
				});
			});
		}

		node('default-btn').addEventListener('click', function() {
			var cancelling = self.state &&
				self.state.pending_android_once === true;
			return act('default_openwrt',
				cancelling ?
					'取消待执行的 Android 单次请求，将默认启动意图设为 OpenWrt，并重新写入 Linux A 的有界试启动记录。此操作不会重启。是否继续？' :
					'将默认启动意图设为 OpenWrt，并写入 Linux A 的有界试启动记录。此操作不会重启。是否继续？',
				'默认 OpenWrt 已保存。');
		});
		node('once-btn').addEventListener('click', function() {
			return act('android_once',
				'将下一次启动指向 Android B，并保留 OpenWrt 默认意图。进入 Android 后不会自动返回 OpenWrt，需要 Android 侧交接。此操作不会重启。是否继续？',
				'Android 单次请求已记录。');
		});
		node('switch-btn').addEventListener('click', function() {
			return act('android_switch',
				'将持久默认启动改为 Android B。此操作不会自动重启；之后是否重启由你决定。是否继续？',
				'默认 Android 已保存。');
		});
		node('refresh-btn').addEventListener('click', refresh);

		paint();
		refresh();
		return root;
	},

	unload: function() {
		this.disposed = true;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
