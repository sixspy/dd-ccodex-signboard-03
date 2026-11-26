window.SB_VIEWS = window.SB_VIEWS || {};
window.SB_VIEWS["publish-view"] = {
  template: `
  <div class="two-col">
    <div>
      <div class="panel">
        <h2>发布上屏
          <span class="badge bad" style="margin-left:8px;">signboard-03 · 关闭窗侧屏案</span>
        </h2>
        <p class="lead">甲：正式事务直写，关闭窗整笔拒写、正式册零增；乙：关闭窗只写影子草案，窗重开后原子升正。两边写口不混用。发布在同事务内联查时段状态并加屏幕锁 + 时段窗锁。</p>
        <div class="row-form">
          <label>屏幕
            <select v-model.number="form.screen_id">
              <option v-for="s in screens" :key="s.id" :value="s.id">{{ s.code }} · {{ s.title }}</option>
            </select>
          </label>
          <label>清单
            <select v-model.number="form.playlist_id">
              <option v-for="p in playlists" :key="p.id" :value="p.id">{{ p.code }} · {{ p.title }}（{{ p.status }}）</option>
            </select>
          </label>
          <label>时段窗
            <select v-model.number="form.window_id">
              <option v-for="w in windows" :key="w.id" :value="w.id">{{ w.code }} · {{ w.title }}（{{ statusLabel(w.status) }}）</option>
            </select>
          </label>
          <label>摘要<input v-model="form.summary" placeholder="摘要" /></label>
        </div>
        <p v-if="selectedWindow && selectedWindow.status!=='open'" class="err">
          ⛔ 选中时段窗 {{ selectedWindow.code }} 已{{ statusLabel(selectedWindow.status) }}：甲路径正式发布将被整笔拒写（409，正式册零增）；乙路径仅可存影子草案，重开后才能升正。
        </p>
        <div class="row-form">
          <button class="primary" @click="official">正式发布（甲）</button>
          <button class="ghost" @click="shadow">写影子草案（乙）</button>
          <input v-model.number="shadowId" type="number" placeholder="影子ID" style="max-width:110px;" />
          <button class="primary" @click="promote">升正影子</button>
        </div>
        <p class="err" v-if="error">{{ error }}</p>
        <p v-if="msg" style="color:var(--accent2);white-space:pre-wrap;">{{ msg }}</p>
      </div>

      <div class="panel">
        <h3>并发压锁 · race_closed_window</h3>
        <p class="lead">双会话对同一屏幕 + 时段窗并发抢“同时段窗发布互斥锁”。原子锁保证临界区重叠时恰好一成一败：败方 409、正式零改，只在变更历史留争用痕。下方连打 5 轮双请求并追加一发 8 并发，便于稳定看到败方。</p>
        <div class="row-form">
          <button class="danger" :disabled="racing" @click="raceClosedWindow">{{ racing ? '压测中…' : '运行 race_closed_window 压锁' }}</button>
        </div>
        <pre v-if="raceLog" style="white-space:pre-wrap;background:#0d1828;padding:12px;border-radius:10px;">{{ raceLog }}</pre>
      </div>

      <div class="panel">
        <h3>正式发布册（official=1）</h3>
        <table>
          <thead><tr><th>ID</th><th>屏幕</th><th>清单</th><th>时段</th><th>窗状态</th><th>版本</th><th>摘要</th></tr></thead>
          <tbody>
            <tr v-for="p in official" :key="p.id" :style="p.window_status!=='open' ? 'background:rgba(255,107,107,.08)' : ''">
              <td>{{ p.id }}</td><td>{{ p.screen_code }}</td><td>{{ p.playlist_code }}</td>
              <td>{{ p.window_code }}</td>
              <td><span class="badge" :class="p.window_status==='open' ? '' : 'bad'">{{ statusLabel(p.window_status) }}</span></td>
              <td>v{{ p.version }}</td><td>{{ p.summary }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
    <div class="panel">
      <h3>影子草案</h3>
      <table>
        <thead><tr><th>ID</th><th>屏幕</th><th>时段</th><th>窗状态</th><th>状态</th><th>摘要</th></tr></thead>
        <tbody>
          <tr v-for="s in shadows" :key="s.id">
            <td>{{ s.id }}</td><td>{{ s.screen_code }}</td><td>{{ s.window_code }}</td>
            <td><span class="badge" :class="s.window_status==='open' ? '' : 'bad'">{{ statusLabel(s.window_status) }}</span></td>
            <td>{{ s.status }}</td><td>{{ s.summary }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`,
  data() {
    return {
      form: { screen_id: 2, playlist_id: 2, window_id: 4, summary: "关闭窗侧屏发布" },
      shadowId: null, official: [], shadows: [], screens: [], playlists: [], windows: [],
      error: "", msg: "", racing: false, raceLog: ""
    };
  },
  computed: {
    selectedWindow() { return this.windows.find(w => w.id === this.form.window_id) || null; }
  },
  async mounted() {
    const [screens, playlists, windows] = await Promise.all([
      SB.api("/api/screens"), SB.api("/api/playlists"), SB.api("/api/windows")
    ]);
    this.screens = screens.items; this.playlists = playlists.items; this.windows = windows.items;
    await this.reload();
  },
  methods: {
    statusLabel(s) { return ({ open: "开放", closed: "已关闭", paused: "已暂停" })[s] || (s || "—"); },
    async reload() {
      this.official = (await SB.api("/api/publish/official")).items;
      this.shadows = (await SB.api("/api/publish/shadows")).items;
      this.windows = (await SB.api("/api/windows")).items;
    },
    async official() {
      this.error = ""; this.msg = "";
      try {
        const r = await SB.api("/api/publish/official", { method: "POST", body: JSON.stringify(this.form) });
        this.msg = "正式发布完成 version=" + r.version; await this.reload();
      } catch (e) { this.error = "已拒写：" + e.message; }
    },
    async shadow() {
      this.error = ""; this.msg = "";
      try {
        const r = await SB.api("/api/publish/shadow", { method: "POST", body: JSON.stringify(this.form) });
        this.msg = "影子已写 id=" + r.id + "（正式区零改）"; this.shadowId = r.id; await this.reload();
      } catch (e) { this.error = e.message; }
    },
    async promote() {
      this.error = ""; this.msg = "";
      try {
        const r = await SB.api("/api/publish/shadow/" + this.shadowId + "/promote", { method: "POST", body: "{}" });
        this.msg = "升正完成 version=" + r.version; await this.reload();
      } catch (e) { this.error = "升正被拒：" + e.message; }
    },
    async _login(u, p) {
      const r = await fetch("/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: u, password: p })
      });
      return (await r.json()).token;
    },
    async _postOfficial(token) {
      const res = await fetch("/api/publish/official", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
        body: JSON.stringify(this.form)
      });
      let data = null; try { data = await res.json(); } catch (e) { /* noop */ }
      return { status: res.status, version: data && data.version };
    },
    async raceClosedWindow() {
      this.racing = true; this.raceLog = ""; this.error = "";
      try {
        const [wt, at] = await Promise.all([this._login("writer", "writer123"), this._login("admin", "admin123")]);
        let log = [];
        let totalLosers = 0, totalWinners = 0;
        for (let k = 0; k < 5; k++) {
          const [a, b] = await Promise.all([this._postOfficial(wt), this._postOfficial(at)]);
          const codes = [a.status, b.status].sort();
          const loser = codes.filter(c => c === 409).length;
          totalLosers += loser; totalWinners += codes.filter(c => c === 200).length;
          log.push(`双请求 第${k + 1}轮: [${codes.join(", ")}]` + (loser ? "  ← 败方 409，仅留争用痕" : "  （两笔在临界区外串行成功）"));
        }
        // 8 发并发，稳定制造重叠败方
        const burst = await Promise.all(Array.from({ length: 8 }, (_, i) => this._postOfficial(i % 2 ? wt : at)));
        const b409 = burst.filter(x => x.status === 409).length;
        const b200 = burst.filter(x => x.status === 200).length;
        log.push(`8 并发压锁: 200×${b200}，409×${b409}（原子锁：重叠临界区唯一胜者）`);
        log.push(`合计败方 ${totalLosers + b409} 次；请到「变更历史」查看 race_closed_window 争用痕。`);
        this.raceLog = log.join("\n");
        await this.reload();
      } catch (e) {
        this.error = e.message;
      } finally { this.racing = false; }
    }
  }
};
