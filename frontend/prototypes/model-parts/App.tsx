import { useState } from "react";
import { ApartmentOutlined, DatabaseOutlined, QuestionCircleOutlined, SearchOutlined } from "@ant-design/icons";
import { Dialog } from "./Editors";
import { applyImport, createModel, resolvePending, removeMember } from "./domain";
import type { Commit, Examples, Receipt } from "./operations";
import { useCatalog } from "./store";
import Workbench from "./Workbench";

function exampleInput() {
  return [
    "PN\t部位\t适用配置\t来源",
    "DEMO-SAS-12G\t存储控制器\t12G SAS\t演示备件表 V1",
    "DEMO-P1600-A\t电源仓\t1600W\t演示备件表 V1",
    "DEMO-DUAL\t扩展槽\t\t演示备件表 V1",
    "DEMO-NEW-01\t前部组件\t\t演示盘点记录",
  ].join("\n");
}

function reviewSheetExample() {
  return [
    "备件 PN\t商城描述（首行）\t核对结果\t适用配置或位置\t核对依据与版本",
    "DEMO-SAS-12G\tSAS 外置扩展卡\t确认纳入\t外接磁盘柜\t演示备件表 V2",
    "DEMO-FAN-C\t低功耗风扇模块\t待核对\t标准散热配置\t演示备件表 V2",
    "DEMO-CABLE-01\t存储背板信号线\t排除\t前部组件\t演示备件表 V2",
  ].join("\n");
}

const examples: Examples = {
  defaultModel: "r6900-g3",
  queries: [
    { title: "机型、部件、规格和库存", caption: "华三6900G3 电源1600W · 有好件", q: "华三6900G3 电源1600W", stock: "good" },
    { title: "同时查两个 PN，任一命中", caption: "DEMO-P1600-A | DEMO-FAN-A", q: "DEMO-P1600-A | DEMO-FAN-A", stock: "all" },
  ],
  paste: exampleInput(), sheet: reviewSheetExample(),
};

export default function App() {
  const local = useCatalog();
  const [help, setHelp] = useState(false);
  const commit: Commit = async (action, revision) => {
    const receipt: Receipt = { revision };
    local.commit(state => {
      if (state.revision !== revision) throw new Error("目录资料刚刚有更新，请重新核对。");
      let next;
      switch (action.action) {
        case "create": {
          const result = createModel(state, action);
          receipt.modelId = result.modelId;
          next = result.state;
          break;
        }
        case "import": {
          const result = applyImport(state, action.modelId, action.text, action.choices);
          Object.assign(receipt, { added: result.added, evidenceAdded: result.evidenceAdded, pending: result.pending, skipped: result.skipped });
          next = result.state;
          break;
        }
        case "resolve":
          next = resolvePending(state, action.pendingId, action.partId, action.source, action.expectedCandidateIds);
          break;
        case "remove":
          next = removeMember(state, action.modelId, action.partId);
          break;
        default: throw new Error("此操作需要连接正式目录。");
      }
      receipt.revision = next.revision;
      return next;
    });
    return receipt;
  };
  return <><Workbench catalog={local.catalog} canMaintain commit={commit} examples={examples}
    noticeBar={local.warning && <div className="store-warning" role="status">{local.warning}<button className="bare" onClick={local.dismissWarning}>关闭提示</button></div>}
    header={<header className="masthead"><div className="masthead-inner">
      <div className="brand"><span className="brand-logo" aria-hidden="true">PN</span><strong>备件图库</strong><span className="brand-divider" /><span className="section-brand">机型目录</span></div>
      <div className="top-actions"><span className="demo-marker"><i />示例数据 · {local.persistent ? "本机保存" : "本次会话"}</span>
        <button className="icon-button" aria-label="原型使用说明" title="原型使用说明" onClick={() => setHelp(true)}><QuestionCircleOutlined aria-hidden="true" /></button></div>
    </div></header>} />
    {help && <Dialog title="使用机型备件池原型" onClose={() => setHelp(false)}>
      <div className="help-body"><h3><SearchOutlined aria-hidden="true" /> 组合查询</h3><p>同组条件同时满足，用竖线 | 分开两组查询可查任一组。库存筛选作用于每组。</p>
        <h3><ApartmentOutlined aria-hidden="true" /> 机型归属</h3><p>在备件档案中可查看适用机型、配置和依据。未找到档案的原号可留在「待核对」。</p>
        <h3><DatabaseOutlined aria-hidden="true" /> 演示数据</h3><p>此原型使用示例资料，修改保存在当前浏览器。</p></div></Dialog>}
  </>;
}
