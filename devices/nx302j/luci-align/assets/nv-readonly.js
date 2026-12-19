'use strict';
'require view';
'require rpc';
'require poll';
'require mu300.common as M';

/*
 * NX302J NV status page.
 * The only RPC declared here is e5-nv.status.  Backups, comparison, import,
 * export and raw-device operations are deliberately absent from this view.
 */
var getStatus = rpc.declare({
	object: 'e5-nv',
	method: 'status',
	nobatch: true,
	expect: { '': {} }
});

function node(tag, text, cls) {
	var item = document.createElement(tag);
	if (text != null) item.textContent = text;
	if (cls) item.className = cls;
	return item;
}

function valueText(value) {
	if (value === true) return M.translate('是');
	if (value === false) return M.translate('否');
	if (value == null || value === '') return '—';
	return String(value);
}

function slotText(value) {
	if (value === 'a' || value === 'b') return value.toUpperCase();
	return value == null || value === '' ? '—' : String(value);
}

return view.extend({
	load: function() {
		return L.resolveDefault(getStatus(), {});
	},

	render: function(initial) {
		M.injectCss();
		M.localizeMenu();
		var root = node('div', null, 'mud');
		root.innerHTML = `
<style>
.nx-nv-readonly{display:grid;gap:14px;min-width:0}
.nx-nv-note{line-height:1.65;overflow-wrap:anywhere}
.nx-nv-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 18px}
.nx-nv-row{display:flex;justify-content:space-between;gap:12px;padding:9px 0;border-bottom:1px solid var(--hairline,var(--border,#ddd));min-width:0}
.nx-nv-row span:last-child{text-align:right;overflow-wrap:anywhere}
@media(max-width:520px){.nx-nv-grid{grid-template-columns:minmax(0,1fr)}}
</style>
<div class="nx-nv-readonly">
  <section class="mud-card">
    <h3>基带 NV · 只读状态</h3>
    <p class="mud-note nx-nv-note">本页仅显示降级后的只读元数据。NX302J 的 NV、校准和身份分区不提供网页导入、导出、比较或写入入口。</p>
    <div class="nx-nv-grid">
      <div class="nx-nv-row"><span>设备配置</span><span id="nx-nv-profile">—</span></div>
      <div class="nx-nv-row"><span>固件槽位</span><span id="nx-nv-slot">—</span></div>
      <div class="nx-nv-row"><span>工作区已初始化</span><span id="nx-nv-initialized">—</span></div>
      <div class="nx-nv-row"><span>只读模式</span><span id="nx-nv-readonly">—</span></div>
      <div class="nx-nv-row"><span>原机校验</span><span id="nx-nv-original">—</span></div>
      <div class="nx-nv-row"><span>工作区校验</span><span id="nx-nv-work">—</span></div>
    </div>
  </section>
  <section class="mud-card">
    <h3>任务与审计摘要</h3>
    <div class="nx-nv-grid">
      <div class="nx-nv-row"><span>当前任务状态</span><span id="nx-nv-job-state">—</span></div>
      <div class="nx-nv-row"><span>最近同步方向</span><span id="nx-nv-sync-direction">—</span></div>
      <div class="nx-nv-row"><span>最近同步结果</span><span id="nx-nv-sync-result">—</span></div>
      <div class="nx-nv-row"><span>需要重启</span><span id="nx-nv-sync-reboot">—</span></div>
      <div class="nx-nv-row"><span>状态原因</span><span id="nx-nv-reason">—</span></div>
      <div class="nx-nv-row"><span>最近错误</span><span id="nx-nv-error">—</span></div>
    </div>
  </section>
</div>`;
		this.root = root;
		this.fill(initial || {});
		var self = this;
		this._refresh = function() {
			if (document.hidden) return Promise.resolve();
			return L.resolveDefault(getStatus(), {}).then(function(data) {
				if (self.root && self.root.isConnected) self.fill(data || {});
			});
		};
		poll.add(this._refresh, 5);
		return root;
	},

	fill: function(data) {
		var q = function(id) { return this.root.querySelector('#nx-nv-' + id); }.bind(this);
		var last = data.last_sync && typeof data.last_sync === 'object' ? data.last_sync : {};
		var job = data.job && typeof data.job === 'object' ? data.job : {};
		var syncResult = last.ok == null ? null : !!last.ok;
		q('profile').textContent = valueText(data.profile);
		q('slot').textContent = slotText(data.firmware_slot);
		q('initialized').textContent = valueText(data.initialized);
		q('readonly').textContent = data.read_only === true ? M.translate('已启用') : M.translate('未确认');
		q('original').textContent = valueText(data.original_validated);
		q('work').textContent = valueText(data.work_validated);
		q('job-state').textContent = valueText(job.state);
		q('sync-direction').textContent = valueText(last.direction);
		q('sync-result').textContent = valueText(syncResult);
		q('sync-reboot').textContent = valueText(last.reboot_required);
		q('reason').textContent = valueText(data.reason);
		q('error').textContent = valueText(job.error || last.error);
	},

	unload: function() {
		if (this._refresh) poll.remove(this._refresh);
		this._refresh = null;
		this.root = null;
	}
});
