'use strict';
'require view';
'require rpc';

var getStatus = rpc.declare({
	object: 'e5-sounds',
	method: 'status',
	expect: {},
	nobatch: true
});

var CSS = `
.nx-sounds-readonly{display:grid;gap:14px;min-width:0}
.nx-sounds-card{padding:20px;border:1px solid var(--border,#d5d9df);border-radius:12px;line-height:1.7}
.nx-sounds-banner{font-weight:600}
.nx-sounds-banner[data-state="unavailable"]{color:var(--danger,#c43d3d)}
.nx-sounds-actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
`;

function normalize(result) {
	if (!result || typeof result !== 'object' || result.ok !== true)
		return { state: 'unavailable', data: null };
	return { state: 'read-only', data: result };
}

function failure() {
	return { state: 'unavailable', data: null };
}

return view.extend({
	load: function() {
		return Promise.resolve().then(getStatus).then(normalize, failure);
	},

	render: function(initial) {
		this.disposed = false;
		var banner = E('p', {
			class: 'nx-sounds-banner',
			id: 'nx-sounds-banner',
			role: 'status',
			'data-state': 'checking'
		}, '正在检查 e5-sounds 后端…');
		var detail = E('p', {
			id: 'nx-sounds-detail'
		}, '当前页面只进行只读状态探测。');
		var button = E('button', {
			type: 'button',
			class: 'cbi-button',
			id: 'nx-sounds-retry'
		}, '重新检查后端');
		var root = E('div', { class: 'nx-sounds-readonly', id: 'nx-sounds-readonly' }, [
			E('style', {}, CSS),
			E('h2', {}, '铃声与通知（只读）'),
			E('section', { class: 'nx-sounds-card' }, [
				banner,
				detail,
				E('p', {}, '本页仅调用 e5-sounds.status。当前部署不提供开启或关闭声音、选择铃声、上传音频、设备试听或恢复默认操作，也不会保存设置或报告写入成功。'),
				E('div', { class: 'nx-sounds-actions' }, [ button ])
			])
		]);
		this.root = root;
		var self = this;
		var probe = function() {
			banner.setAttribute('data-state', 'checking');
			banner.textContent = '正在检查 e5-sounds 后端…';
			detail.textContent = '当前页面只进行只读状态探测。';
			button.disabled = true;
			return Promise.resolve().then(getStatus).then(normalize, failure).then(function(result) {
				if (!self.disposed && root.isConnected)
					self.paint(result);
			});
		};
		button.addEventListener('click', probe);
		this.paint = function(result) {
			var state = result && result.state ? result : failure();
			if (state.state === 'checking') {
				banner.setAttribute('data-state', 'checking');
				banner.textContent = '正在检查 e5-sounds 后端…';
				detail.textContent = '当前页面只进行只读状态探测。';
				button.disabled = true;
				return;
			}
			banner.setAttribute('data-state', state.state);
			if (state.state === 'read-only') {
				banner.textContent = '后端已响应（只读探测）。';
				detail.textContent = '检测到 e5-sounds.status 后端。当前页面仍不开放修改、上传、试听或恢复默认操作，所有写权限保持关闭。';
			} else {
				banner.textContent = '当前不可用：未检测到可用的 e5-sounds 后端。';
				detail.textContent = 'e5-sounds.status 未返回成功结果。当前部署缺少铃声与通知后端，本页不会显示保存成功或提供无效的写入按钮。';
			}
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
