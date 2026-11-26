window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["screens-view"] = {
  template: `
  <div class="panel">
    <h2>屏幕台账
      <span class="badge bad" style="margin-left:8px;">signboard-03 · 关闭窗侧屏案</span>
    </h2>
    <p class="lead">物理终端绑定分区、分辨率与在线状态，并对账当前正式发布所挂时段窗；若正式发布指向已关闭窗，账实标红且求值黑屏。</p>
    <table>
      <thead><tr><th>编码</th><th>标题</th><th>分区</th><th>分辨率</th><th>状态</th><th>风险</th><th>正式版本/时段</th><th>账实</th></tr></thead>
      <tbody>
        <tr v-for="s in items" :key="s.id" :style="s.closed_window_bound ? 'background:rgba(255,107,107,.08)' : ''">
          <td>{{ s.code }}</td><td>{{ s.title }}</td><td>{{ s.zone_title }}</td>
          <td>{{ s.resolution }}</td>
          <td><span class="badge" :class="s.status==='online'?'':(s.status==='maintenance'?'bad':'warn')">{{ s.status_label }}</span></td>
          <td>{{ s.risk_level }}</td>
          <td v-if="s.official_pub_id">
            v{{ s.official_version }} · {{ s.window_code }}
            <span class="badge" :class="s.window_status==='open' ? '' : 'bad'">{{ statusLabel(s.window_status) }}</span>
          </td>
          <td v-else class="hint">无正式发布</td>
          <td>
            <span class="badge bad" v-if="s.closed_window_bound">关闭窗挂屏 · 求值黑屏</span>
            <span class="badge" v-else-if="s.official_pub_id">一致</span>
            <span class="hint" v-else>—</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>`,
  data() { return { items: [] }; },
  async mounted() { this.items = (await SB.api("/api/screens")).items; },
  methods: {
    statusLabel(s) { return ({ open: "开放", closed: "已关闭", paused: "已暂停" })[s] || (s || "—"); }
  }
};
