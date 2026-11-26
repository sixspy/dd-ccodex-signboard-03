window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["windows-view"] = {
  template: `
  <div class="panel">
    <h2>时段窗
      <span class="badge bad" style="margin-left:8px;">signboard-03 · 关闭窗侧屏案</span>
    </h2>
    <p class="lead">限制清单在哪些钟点与星期可上屏。时段状态与发布册同库对账：窗一旦关闭，正式发布整笔拒写、求值立即黑屏；关闭窗只允许保留影子草案，重开后方可升正。</p>
    <p class="err" v-if="error">{{ error }}</p>
    <p v-if="msg" style="color:var(--accent2)">{{ msg }}</p>
    <table>
      <thead>
        <tr>
          <th>编码</th><th>标题</th><th>起止</th><th>星期</th><th>状态</th>
          <th>发布册对账（正式）</th><th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="w in items" :key="w.id" :style="w.ledger_conflict ? 'background:rgba(255,107,107,.08)' : ''">
          <td>{{ w.code }}</td>
          <td>{{ w.title }}<div class="hint" v-if="w.note">{{ w.note }}</div></td>
          <td>{{ w.start_hm }} — {{ w.end_hm }}<div class="hint">{{ w.span_min }} 分钟</div></td>
          <td>{{ w.weekdays }}</td>
          <td>
            <span class="badge" :class="w.status==='open' ? '' : 'bad'">{{ statusLabel(w.status) }}</span>
          </td>
          <td>
            <span v-if="w.official_pub_count>0">
              <b>{{ w.official_pub_count }}</b> 条 · {{ (w.bound_screen_codes||[]).join('、') }}
            </span>
            <span v-else class="hint">无正式绑定</span>
            <div v-if="w.ledger_conflict" style="margin-top:4px;">
              <span class="badge bad">账实冲突：窗已关仍有正式发布在册 · 求值黑屏</span>
            </div>
            <div v-else-if="w.ledger_state==='on_book'" style="margin-top:4px;">
              <span class="badge">账实一致 · 开放在播</span>
            </div>
          </td>
          <td>
            <button class="ghost" v-if="w.status!=='open'" :disabled="busy===w.id" @click="setStatus(w,'open')">重开</button>
            <button class="danger" v-else :disabled="busy===w.id" @click="setStatus(w,'closed')">关闭</button>
          </td>
        </tr>
      </tbody>
    </table>
    <p class="hint" style="margin:10px 0 14px;">关闭/重开与发布写口共用 window:{id} 互斥锁；只读账号操作会被 403 拒绝。</p>
  </div>`,
  data() {
    return { items: [], error: "", msg: "", busy: null };
  },
  async mounted() { await this.reload(); },
  methods: {
    statusLabel(s) { return ({ open: "开放", closed: "已关闭", paused: "已暂停" })[s] || s; },
    async reload() {
      this.error = "";
      try { this.items = (await SB.api("/api/windows")).items; }
      catch (e) { this.error = e.message; }
    },
    async setStatus(w, status) {
      this.error = ""; this.msg = ""; this.busy = w.id;
      try {
        const r = await SB.api(`/api/windows/${w.id}`, {
          method: "PATCH",
          body: JSON.stringify({ status })
        });
        this.msg = `${w.code} 已${status === "open" ? "重开" : "关闭"}` +
          (r.official_bound ? `（在册正式发布 ${r.official_bound} 条，求值将黑屏）` : "");
        await this.reload();
      } catch (e) { this.error = e.message; }
      finally { this.busy = null; }
    }
  }
};
