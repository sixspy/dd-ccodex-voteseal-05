window.VSProposals = {
  data() {
    return {
      rows: [], err: "", okMsg: "", detail: null, detailReceipt: null,
      form: { code: "", council_id: 1, title: "", body: "", calldata_digest: "", note: "" },
      pub: { snapshot_id: 1, voting_secs: 3600 }
    };
  },
  async mounted(){ await this.load(); },
  methods: {
    async load(){ try{ this.rows = await VSApi.proposals(); this.err=""; } catch(e){ this.err=e.message; } },
    async create(){ try{ await VSApi.createProposal(this.form); await this.load(); } catch(e){ this.err=e.message; } },
    async open(id){
      try{
        this.detail = await VSApi.getProposal(id);
        const receipts = await VSApi.receipts();
        this.detailReceipt = receipts.find(r => r.proposal_id === id && r.status === "official") || null;
      } catch(e){ this.err=e.message; }
    },
    async publish(id){ try{ await VSApi.publishProposal(id, this.pub); await this.load(); await this.open(id); } catch(e){ this.err=e.message; } },
    async tally(id){ try{ await VSApi.tallyProposal(id); await this.load(); await this.open(id); } catch(e){ this.err=e.message; } },
    async cancel(id){ try{ await VSApi.cancelProposal(id); await this.load(); } catch(e){ this.err=e.message; } },
    fmt(ts){ return ts ? new Date(ts*1000).toLocaleString() : "-"; },
  },
  template: `
  <div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="panel">
      <h2>起草提案</h2>
      <div class="form-row">
        <div class="field"><label>编号</label><input v-model="form.code" /></div>
        <div class="field"><label>议事会</label><input type="number" v-model.number="form.council_id" /></div>
        <div class="field"><label>标题</label><input v-model="form.title" /></div>
        <div class="field"><label>调用摘要</label><input v-model="form.calldata_digest" /></div>
      </div>
      <div class="field"><label>正文</label><textarea v-model="form.body"></textarea></div>
      <button class="btn" @click="create">保存草稿</button>
    </div>
    <div class="panel">
      <h2>提案列表</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>标题</th><th>状态</th><th>赞成/反对/弃权</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.id">
              <td>{{ r.code }}</td><td>{{ r.title }}</td>
              <td><span class="tag">{{ r.status }}</span></td>
              <td>{{ r.yes_power }} / {{ r.no_power }} / {{ r.abstain_power }}</td>
              <td>
                <button class="btn ghost" @click="open(r.id)">打开</button>
                <button class="btn ghost" v-if="r.status==='draft'" @click="publish(r.id)">公示投票</button>
                <button class="btn ghost" v-if="r.status==='voting'" @click="tally(r.id)">计票</button>
                <button class="btn ghost" v-if="['draft','voting'].includes(r.status)" @click="cancel(r.id)">取消</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="form-row" style="margin-top:0.75rem">
        <div class="field"><label>公示用快照 ID</label><input type="number" v-model.number="pub.snapshot_id" /></div>
        <div class="field"><label>投票秒数</label><input type="number" v-model.number="pub.voting_secs" /></div>
      </div>
    </div>
    <div class="panel" v-if="detail">
      <h2>提案详情 {{ detail.code }}</h2>
      <p>{{ detail.body }}</p>
      <p>调用摘要：{{ detail.calldata_digest }} · 快照 {{ detail.snapshot_id }}</p>
      <h2>执行三态对照</h2>
      <table>
        <thead><tr><th>提案态</th><th>正式回执</th><th>时锁态</th><th>同刻</th></tr></thead>
        <tbody>
          <tr>
            <td><span class="tag" :class="detail.status==='executed'?'ok':''">{{ detail.status }}</span></td>
            <td>
              <span v-if="detailReceipt" class="tag ok">{{ detailReceipt.code }}</span>
              <span v-else class="tag" :class="detail.status==='executed'?'bad':''">{{ detail.status==='executed' ? '缺正式回执' : '未执行' }}</span>
            </td>
            <td>
              <span v-if="detailReceipt" class="tag" :class="detailReceipt.queue_status==='executed'?'ok':'bad'">{{ detailReceipt.queue_status }}</span>
              <span v-else>-</span>
            </td>
            <td>
              <span v-if="detailReceipt" class="mono">{{ fmt(detailReceipt.created_at) }}</span>
              <span v-else>-</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p class="msg" v-if="detail.status==='executed' && !detailReceipt">
        提案标为 executed 但无正式回执：该执行未核销，属影子执行，不计已上链。
      </p>
    </div>
  </div>`
};
