window.VSTimelock = {
  data() {
    return {
      rows: [],
      err: "",
      okMsg: "",
      form: { code: "", proposal_id: 2, note: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        this.rows = await VSApi.timelock();
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async enqueue() {
      this.okMsg = "";
      try {
        const q = await VSApi.enqueue(this.form);
        this.okMsg = `已入队 ${q.code}（queued），ETA 前不可执行`;
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async ready(id) {
      this.okMsg = "";
      try {
        await VSApi.markReady(id);
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async cancel(id) {
      this.okMsg = "";
      try {
        await VSApi.cancelQueue(id);
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    canExecute(r) {
      return r.status === "ready";
    },
    fmt(ts) {
      return ts ? new Date(ts * 1000).toLocaleString() : "-";
    },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="msg ok" v-if="okMsg">{{ okMsg }}</div>
    <div class="panel">
      <h2>入队时锁</h2>
      <p class="msg">入队后为 queued；到期并经「标为可执行」后才是 ready，只有 ready 可写执行回执。</p>
      <div class="form-row">
        <div class="field"><label>编号</label><input v-model="form.code" /></div>
        <div class="field"><label>已通过提案 ID</label><input type="number" v-model.number="form.proposal_id" /></div>
      </div>
      <button class="btn" @click="enqueue">入队</button>
    </div>
    <div class="panel">
      <h2>时锁队列</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>提案</th><th>状态</th><th>ETA</th><th>可执行</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td>
              <td>{{ r.proposal_id }}</td>
              <td><span class="tag" :class="r.status==='ready'?'ok':(r.status==='queued'?'warn':'')">{{ r.status }}</span></td>
              <td>{{ fmt(r.eta_at) }}</td>
              <td><span class="tag" :class="canExecute(r)?'ok':'bad'">{{ canExecute(r) ? '仅此时可执行' : '禁止执行' }}</span></td>
              <td>
                <button class="btn ghost" v-if="r.status==='queued'" @click="ready(r.id)">标为可执行</button>
                <button class="btn ghost" v-if="['queued','ready'].includes(r.status)" @click="cancel(r.id)">取消</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
