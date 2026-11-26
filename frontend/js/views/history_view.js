window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["history-view"] = {
  template: `
  <div class="panel">
    <h2>变更历史
      <span class="badge bad" style="margin-left:8px;">signboard-03 · 关闭窗侧屏案</span>
    </h2>
    <p class="lead">发布、撤屏、覆盖、时段窗变更与并发争用痕同源可追溯。race_closed_window 的败方只在此留痕，不产生任何正式写入。</p>
    <div class="row-form" style="grid-template-columns:auto auto 1fr;">
      <button :class="onlyContention ? 'primary' : 'ghost'" @click="toggleFilter">{{ onlyContention ? '只看争用痕 ✓' : '只看争用痕' }}</button>
      <button class="ghost" @click="reload">刷新</button>
      <span class="hint" style="align-self:center;">共 {{ items.length }} 条</span>
    </div>
    <table>
      <thead><tr><th>ID</th><th>实体</th><th>动作</th><th>详情</th><th>操作者</th></tr></thead>
      <tbody>
        <tr v-for="h in items" :key="h.id" :style="isContention(h) ? 'background:rgba(240,162,2,.08)' : ''">
          <td>{{ h.id }}</td>
          <td>{{ h.entity_kind }}#{{ h.entity_id }}</td>
          <td><span class="badge" :class="actionClass(h.action)">{{ h.action }}</span></td>
          <td>{{ h.detail }}</td>
          <td>{{ h.actor }}</td>
        </tr>
      </tbody>
    </table>
    <p class="hint" v-if="!items.length" style="padding:12px 0;">暂无记录。</p>
  </div>`,
  data() { return { items: [], onlyContention: false, all: [] }; },
  async mounted() { await this.reload(); },
  methods: {
    isContention(h) {
      const a = String(h.action || ""); const d = String(h.detail || "");
      return a.includes("contend") || a.includes("race") || d.includes("race_closed_window") || d.includes("争用");
    },
    actionClass(a) {
      if (a.includes("lost") || a.includes("denied")) return "bad";
      if (a.includes("contention") || a.includes("race")) return "warn";
      if (a.includes("official") || a.includes("promote")) return "";
      return "warn";
    },
    async reload() {
      const q = this.onlyContention ? "/api/history/contention?limit=300" : "/api/history?limit=300";
      this.items = (await SB.api(q)).items;
      this.all = this.items;
    },
    async toggleFilter() {
      this.onlyContention = !this.onlyContention;
      await this.reload();
    }
  }
};
