'use strict';
'require view';
'require rpc';
'require ui';
'require dom';

// NX302J_HOTSPOT_LUCI_VIEW_V1
const callNxHotspotStatus = rpc.declare({
	object: 'nxhotspot',
	method: 'status',
	expect: {}
});
const callNxHotspotSet = rpc.declare({
	object: 'nxhotspot',
	method: 'set',
	params: [ 'enabled' ]
});

function callNxHotspotUpdate(changes) {
	return rpc.request('nxhotspot', 'update', changes);
}

function resultError(result) {
	return result && result.ok === false && typeof result.error === 'string'
		? result.error : '热点操作失败';
}

function statusText(status) {
	if (!status || status.available !== true)
		return _('热点配置不可读');
	if (status.up === true)
		return _('运行中');
	if (status.configured === true)
		return _('已配置，当前关闭');
	return _('未配置');
}

return view.extend({
	load: function() {
		return callNxHotspotStatus().catch(function() {
			return { available: false, configured: false };
		});
	},

	render: function(status) {
		this.status = status || { available: false, configured: false };
		const available = this.status.available === true;
		const ssid = available && typeof this.status.ssid === 'string'
			? this.status.ssid : '';
		const channel = available && this.status.channel != null
			? `${this.status.channel}${this.status.band ? ' · ' + this.status.band : ''}`
			: '-';
		const encryption = available
			? (this.status.secured === true ? 'WPA2-PSK' : _('开放网络'))
			: '-';

		const summary = E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, _('NX302J 热点')),
			E('p', {}, [
				_('管理者'), ': ', E('code', {}, this.status.owner || 'hostapd.wlan0'), ' · ',
				_('状态'), ': ', statusText(this.status), ' · ',
				_('信道'), ': ', channel, ' · ',
				_('加密'), ': ', encryption
			]),
			E('p', { 'class': 'alert-message notice' },
				_('此页通过 NX302J rpcd 调用标准 UCI/netifd 热点后端，由 backend 提交 wireless UCI 并重载无线服务。'))
		]);

		if (!available) {
			return E([ summary, E('p', {}, _('当前没有可管理的热点配置。')) ]);
		}

		const enabled = E('input', {
			'type': 'checkbox',
			'checked': this.status.up === true
		});
		const ssidInput = E('input', {
			'type': 'text',
			'class': 'cbi-input-text',
			'value': ssid,
			'maxlength': '32',
			'autocomplete': 'off'
		});
		const passwordInput = E('input', {
			'type': 'password',
			'class': 'cbi-input-password',
			'value': '',
			'maxlength': '63',
			'autocomplete': 'new-password',
			'placeholder': _('留空表示不修改密码')
		});
		this.enabledInput = enabled;
		this.ssidInput = ssidInput;
		this.passwordInput = passwordInput;

		const form = E('div', { 'class': 'cbi-section' }, [
			E('h3', {}, _('热点设置')),
			E('div', { 'class': 'cbi-value' }, [
				E('label', { 'class': 'cbi-value-title' }, _('启用热点')),
				E('div', { 'class': 'cbi-value-field' }, enabled)
			]),
			E('div', { 'class': 'cbi-value' }, [
				E('label', { 'class': 'cbi-value-title' }, _('热点名称')),
				E('div', { 'class': 'cbi-value-field' }, ssidInput)
			]),
			E('div', { 'class': 'cbi-value' }, [
				E('label', { 'class': 'cbi-value-title' }, _('新密码')),
				E('div', { 'class': 'cbi-value-field' }, passwordInput)
			]),
			E('div', { 'class': 'right' }, [
				E('button', {
					'class': 'cbi-button cbi-button-apply important',
					'click': ui.createHandlerFn(this, 'handleApply')
				}, _('应用'))
			])
		]);

		return E([ summary, form ]);
	},

	handleApply: function() {
		const status = this.status || {};
		const enabled = this.enabledInput.checked;
		const ssidInput = this.ssidInput;
		const passwordInput = this.passwordInput;
		const changed = {};
		if (ssidInput.value !== status.ssid)
			changed.ssid = ssidInput.value;
		if (passwordInput.value.length)
			changed.password = passwordInput.value;

		const tasks = [];
		if (Object.keys(changed).length)
			tasks.push(() => callNxHotspotUpdate(changed));
		if (enabled !== (status.up === true))
			tasks.push(() => callNxHotspotSet(enabled));
		if (!tasks.length) {
			ui.addNotification(null, E('p', {}, _('没有需要应用的更改。')));
			return Promise.resolve();
		}

		let chain = Promise.resolve();
		for (const task of tasks)
			chain = chain.then(task).then(function(result) {
				if (!result || result.ok !== true)
					throw new Error(resultError(result));
			});

		return chain.then(function() {
			passwordInput.value = '';
			ui.addNotification(null, E('p', {}, _('热点设置已应用。')));
			return callNxHotspotStatus().then(L.bind(function(next) {
				this.status = next;
				window.location.reload();
			}, this));
		}).catch(function(error) {
			ui.addNotification(null, E('p', {}, error.message || '热点操作失败'));
		});
	}
});
