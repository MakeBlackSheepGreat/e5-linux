'use strict';
'require view';
'require rpc';

var getStatus = rpc.declare({
	object: 'e5-nv',
	method: 'status',
	expect: {},
	nobatch: true
});

var CSS = `
.nx-nv-readonly{display:grid;gap:14px;min-width:0}
.nx-nv-banner{padding:12px 14px;border:1px solid var(--border,#d5d9df);border-radius:8px;line-height:1.65}
.nx-nv-banner[data-state="unavailable"],.nx-nv-banner[data-state="not-readonly"]{border-color:var(--danger,#c43d3d);color:var(--danger,#c43d3d)}
.nx-nv-note{line-height:1.65;overflow-wrap:anywhere}
.nx-nv-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 18px}
.nx-nv-row{display:flex;justify-content:space-between;gap:12px;padding:9px 0;border-bottom:1px solid var(--hairline,var(--border,#ddd));min-width:0}
.nx-nv-row span:last-child{text-align:right;overflow-wrap:anywhere}
@media(max-width:520px){.nx-nv-grid{grid-template-columns:minmax(0,1fr)}}
`;

function normalize(result) {
	if (!result || typeof result !== 'object' || result.ok !== true)
		return { state: 'unavailable', data: null };
	if (result.read_only !== true)
		return { state: 'not-readonly', data: null };
	return { state: 'available', data: result };
}

function failure() {
	return { state: 'unavailable', data: null };
}

function textValue(value, unavailable) {
	if (unavailable)
		return '不可用';
	if (value === true)
		return '是';
	if (value === false)
		return '否';
	if (value == null || value === '')
		return '—';
	return String(value);
}

function slotValue(value, unavailable) {
	if (unavailable)
		return '不可用';
	if (value === 'a' || value === 'b')
		return value.toUpperCase();
	return value == null || value === '' ? '—' : String(value);
}

function row(label, id) {
	return E('div', { class: 'nx-nv-row' }, [
		E('span', {}, label),
		E('span', { id: id }, '正在检查')
	]);
}

return view.extend({
	load: function() {
		return Promise.resolve().then(getStatus).then(normalize, failure);
	},

	render: function(initial) {
		this.disposed = false;
		var banner = E('div', {
			class: 'nx-nv-banner',
			id: 'nx-nv-banner',
			role: 'status',
			'data-state': 'checking'
		}, '正在检查 e5-nv 只读后端…');
		var button = E('button', {
			type: 'button',
			class: 'cbi-button',
			id: 'nx-nv-retry'
		}, '重新检查只读后端');
		var root = E('div', { class: 'nx-nv-readonly', id: 'nx-nv-page' }, [
			E('style', {}, CSS),
			E('section', { class: 'cbi-section' }, [
				E('h2', {}, '基带 NV · 只读状态'),
				banner,
				E('p', { class: 'nx-nv-note' }, '本页只调用 e5-nv.status，仅显示声明 read_only=true 的降级元数据。NX302J 不提供网页导入、导出、比较、备份、同步、下载或写入入口。'),
				E('div', {}, [ button ])
			]),
			E('section', { class: 'cbi-section' }, [
				E('h3', {}, '设备与校验'),
				E('div', { class: 'nx-nv-grid' }, [
					row('设备配置', 'nx-nv-profile'),
					row('固件槽位', 'nx-nv-slot'),
					row('工作区已初始化', 'nx-nv-initialized'),
					row('只读模式', 'nx-nv-readonly'),
					row('原机校验', 'nx-nv-original'),
					row('工作区校验', 'nx-nv-work')
				])
			]),
			E('section', { class: 'cbi-section' }, [
				E('h3', {}, '任务与审计摘要'),
				E('div', { class: 'nx-nv-grid' }, [
					row('当前任务状态', 'nx-nv-job-state'),
					row('最近同步方向', 'nx-nv-sync-direction'),
					row('最近同步结果', 'nx-nv-sync-result'),
					row('需要重启', 'nx-nv-sync-reboot'),
					row('状态原因', 'nx-nv-reason'),
					row('最近错误', 'nx-nv-error')
				])
			])
		]);
		this.root = root;
		var self = this;
		var probe = function() {
			banner.setAttribute('data-state', 'checking');
			banner.textContent = '正在检查 e5-nv 只读后端…';
			button.disabled = true;
			return Promise.resolve().then(getStatus).then(normalize, failure).then(function(result) {
				if (!self.disposed && root.isConnected)
					self.paint(result);
			});
		};
		button.addEventListener('click', probe);
		this.paint = function(result) {
			var state = result && result.state ? result : failure();
			var data = state.data || {};
			if (state.state === 'checking') {
				banner.setAttribute('data-state', 'checking');
				banner.textContent = '正在检查 e5-nv 只读后端…';
				button.disabled = true;
				return;
			}
			var unavailable = state.state !== 'available';
			banner.setAttribute('data-state', state.state);
			if (state.state === 'available')
				banner.textContent = '只读状态可用：仅显示 e5-nv.status 返回的降级元数据。';
			else if (state.state === 'not-readonly')
				banner.textContent = '已停用：e5-nv 后端未声明 read_only=true，本页不读取其数据，也不提供写操作。';
			else
				banner.textContent = '不可用：未检测到可用的 e5-nv 只读后端（e5-nv.status）。当前无法读取 NV 元数据，本页不会显示为成功。';
			var set = function(id, value) {
				var target = root.querySelector('#' + id);
				if (target)
					target.textContent = value;
			};
			var last = data.last_sync && typeof data.last_sync === 'object' ? data.last_sync : {};
			var job = data.job && typeof data.job === 'object' ? data.job : {};
			set('nx-nv-profile', textValue(data.profile, unavailable));
			set('nx-nv-slot', slotValue(data.firmware_slot, unavailable));
			set('nx-nv-initialized', textValue(data.initialized, unavailable));
			set('nx-nv-readonly', unavailable ? '不可用' : data.read_only === true ? '已启用' : '未确认');
			set('nx-nv-original', textValue(data.original_validated, unavailable));
			set('nx-nv-work', textValue(data.work_validated, unavailable));
			set('nx-nv-job-state', textValue(job.state, unavailable));
			set('nx-nv-sync-direction', textValue(last.direction, unavailable));
			set('nx-nv-sync-result', textValue(last.ok == null ? null : !!last.ok, unavailable));
			set('nx-nv-sync-reboot', textValue(last.reboot_required, unavailable));
			set('nx-nv-reason', textValue(data.reason, unavailable));
			set('nx-nv-error', textValue(job.error || last.error, unavailable));
			button.disabled = false;
		};
		this.paint(initial || { state: 'checking' });
		if (initial && initial.state === 'unavailable')
			button.disabled = false;
		return root;
	},

	unload: function() {
		this.disposed = true;
		this.root = null;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
