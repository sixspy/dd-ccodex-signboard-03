window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["evaluate-view"] = {
  template: `
  <div class="panel">
    <h2>在线求值
      <span class="badge bad" style="margin-left:8px;">signboard-03 · 关闭窗侧屏案</span>
    </h2>
    <p class="lead">给定屏幕与时刻，计算应播内容（覆盖优先）。求值与正式发布册、时段状态同源联查：时段窗关闭时，哪怕钟点落在区间内也立即黑屏，绝不吐清单假绿。</p>
    <div class="row-form">
      <label>屏幕
        <select v-model.number="screen_id">
          <option v-for="s in screens" :key="s.id" :value="s.id">{{ s.code }} · {{ s.title }}</option>
        </select>
      </label>
      <input v-model="now_hm" placeholder="HH:MM" />
      <input v-model="weekday" placeholder="星期1-7" style="max-width:110px;" />
      <button class="primary" @click="run">求值</button>
      <button class="ghost" @click="quick('10:00','1')">日间 10:00</button>
      <button class="ghost" @click="loadReconcile">刷新对账</button>
    </div>

    <div v-if="result && result.blocked" style="background:rgba(255,107,107,.12);border:1px solid var(--danger);border-radius:10px;padding:12px;margin-bottom:12px;">
      <b class="err">⛔ 已黑屏 / 禁播：</b>{{ result.reason }}
      <span class="badge bad" style="margin-left:8px;">window_status={{ result.window_status }}</span>
      <span class="badge bad">on_air=false</span>
    </div>
    <div v-else-if="result && result.on_air" style="background:rgba(62,207,142,.12);border:1px solid var(--accent2);border-radius:10px;padding:12px;margin-bottom:12px;">
      <b style="color:var(--accent2);">● 正在播出</b>
      <span class="hint" style="margin-left:8px;">同源 publication_id={{ result.publication_id }} · v{{ result.version }} · {{ result.window_code }}</span>
    </div>

    <pre style="white-space:pre-wrap;background:#0d1828;padding:12px;border-radius:10px;">{{ resultText }}</pre>
    <p class="err" v-if="error">{{ error }}</p>
  </div>

  <div class="panel" v-if="reconcile.length">
    <h3>账实对账总览 <span class="badge bad" v-if="conflicts">冲突 {{ conflicts }}</span><span class="badge" v-else>无冲突</span></h3>
    <p class="lead">LEFT JOIN 正式发布册与时段窗；closed_window_bound / ledger_conflict 即“正式册仍挂关闭窗”的账实冲突。</p>
    <table>
      <thead><tr><th>屏幕</th><th>正式版本</th><th>时段窗</th><th>窗状态</th><th>账实</th></tr></thead>
      <tbody>
        <tr v-for="r in reconcile" :key="r.screen_id" :style="r.ledger_conflict ? 'background:rgba(255,107,107,.08)' : ''">
          <td>{{ r.screen_code }} · {{ r.screen_title }}</td>
          <td v-if="r.publication_id">v{{ r.version }} (#{{ r.publication_id }})</td>
          <td v-else class="hint">无正式发布</td>
          <td>{{ r.window_code || '—' }} <span class="badge" :class="r.window_status==='open' ? '' : 'bad'" v-if="r.window_status">{{ statusLabel(r.window_status) }}</span></td>
          <td><span class="badge bad" v-if="r.ledger_conflict">冲突 · 关闭窗挂正式册</span><span class="badge" v-else-if="r.has_official">一致</span><span class="hint" v-else>空</span></td>
        </tr>
      </tbody>
    </table>
  </div>`,
  data() {
    return {
      screen_id: 2, now_hm: "10:30", weekday: "1",
      screens: [], resultText: "", result: null, error: "",
      reconcile: [], conflicts: 0
    };
  },
  async mounted() {
    this.screens = (await SB.api("/api/screens")).items;
    await this.loadReconcile();
  },
  methods: {
    statusLabel(s) { return ({ open: "开放", closed: "已关闭", paused: "已暂停" })[s] || s; },
    quick(hm, wd) { this.now_hm = hm; this.weekday = wd; this.run(); },
    async run() {
      this.error = ""; this.result = null;
      try {
        const r = await SB.api("/api/evaluate/screen", {
          method: "POST",
          body: JSON.stringify({ screen_id: this.screen_id, now_hm: this.now_hm, weekday: this.weekday })
        });
        this.result = r;
        this.resultText = JSON.stringify(r, null, 2);
        this.loadReconcile();
      } catch (e) { this.error = e.message; }
    },
    async loadReconcile() {
      try {
        const r = await SB.api("/api/evaluate/reconcile");
        this.reconcile = r.items; this.conflicts = r.conflicts;
      } catch (e) { this.error = e.message; }
    }
  }
};
