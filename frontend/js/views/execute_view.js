window.VSExecute = {
  data() {
    return {
      rows: [],
      err: "",
      okMsg: "",
      form: { code: "", queue_id: 1, note: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        this.rows = await VSApi.receipts();
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    tri(r) {
      return r.status === "official" && r.queue_status === "executed" && r.proposal_status === "executed";
    },
    async run() {
      this.okMsg = "";
      try {
        const r = await VSApi.execute(this.form);
        const sum = await VSApi.getProposal(r.proposal_id);
        this.okMsg = `回执 ${r.code} 已落正式；提案 ${sum.code} → ${sum.status}；摘要 ${r.tx_digest}`;
        this.form.code = "";
        await this.load();
      } catch (e) {
        this.err = `执行未落账（整笔回滚）：${e.message}`;
      }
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
      <h2>执行到期提案</h2>
      <p class="msg">仅时锁 ready 可执行。正式回执、时锁 executed、提案 executed 同一事务落账，缺一即整笔回滚。</p>
      <div class="form-row">
        <div class="field"><label>回执号</label><input v-model="form.code" /></div>
        <div class="field"><label>时锁条目 ID（必须 ready）</label><input type="number" v-model.number="form.queue_id" /></div>
      </div>
      <button class="btn" @click="run">写入正式执行回执</button>
    </div>
    <div class="panel">
      <h2>执行回执 · 三态对照</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>回执</th><th>提案</th><th>队列</th><th>时锁态</th><th>提案态</th><th>同源</th><th>摘要</th><th>执行人</th><th>落账时刻</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td>
              <td>{{ r.proposal_code || r.proposal_id }}</td>
              <td>{{ r.queue_code || r.queue_id || '-' }}</td>
              <td><span class="tag" :class="r.queue_status==='executed'?'ok':'bad'">{{ r.queue_status || '缺' }}</span></td>
              <td><span class="tag" :class="r.proposal_status==='executed'?'ok':'bad'">{{ r.proposal_status || '缺' }}</span></td>
              <td><span class="tag" :class="tri(r)?'ok':'bad'">{{ tri(r) ? '对齐' : '不同源' }}</span></td>
              <td class="mono">{{ r.tx_digest }}</td>
              <td>{{ r.executed_by }}</td>
              <td>{{ fmt(r.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>`
};
