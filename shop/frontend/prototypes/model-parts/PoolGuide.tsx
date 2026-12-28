import { useState } from "react";
import { Dialog } from "./Editors";

const topics = {
  find: {
    name: "查替换件",
    steps: ["在机型目录选定服务器。手机上使用「机型范围」下拉框。", "在「融合查询」输入安装部位、PN 或规格。图中搜索的是「后置电源仓」。", "点击结果中的备件名称，打开该 PN 的档案。", "在对应机型下核对安装位置、适用配置和归属依据，再决定能否替换。"],
  },
  compose: {
    name: "组合估价",
    steps: ["打开「组合与估价」，确认本次配置的机型。", "按安装部位选择适用的 PN。可以把用不到的部位留空。", "输入该部位的用量和参考单价。图中电源用量为 2，单价为 120 元。", "所选电源小计为 240 元。还有部件缺价时只显示已知小计。要发出这次配置和价格，点「导出组合 Excel」。"],
  },
  export: {
    name: "导出备件清单",
    steps: ["在页头点「导出 Excel」。只需几个 PN 时，先在清单里勾选，再点「导出已选」。", "选择导出范围。可按当前筛选、已选 PN、整池或多个池导出。", "选「勾选多个机型池」时，逐一勾选要交付的机型。", "需要带图清单时，勾选「嵌入 PN 缩略图」。", "点「下载 Excel」保存备件清单。"],
  },
  manage: {
    name: "维护机型池",
    steps: ["选中一个机型，展开「管理池」，从「改池名」「合并池」「删除池」中选择操作。", "合并时选择接收备件的目标池。图中是将 G3 合入 G5。", "点「核对变更」进入确认页，可在这里返回修改。", "核实目标池、重复 PN 数和原池归档的影响。确定要合并时才点「确认合并池」；只想演练时点「取消」。"],
  },
} as const;

type Topic = keyof typeof topics;
export type GuideImages = Record<Topic, string>;

export function PoolGuide({ images, canMaintain, onClose }: { images: GuideImages; canMaintain: boolean; onClose: () => void }) {
  const [selected, setSelected] = useState<Topic>("find");
  const topic = topics[selected];
  const available: Topic[] = ["find", "compose", "export"];
  if (canMaintain) available.push("manage");
  return <Dialog title="整机池使用指南" wide className="pool-guide" onClose={onClose}>
    <div className="ppe-body">
      <nav aria-label="选择操作指南">{available.map(key => <button type="button" className="btn" key={key}
        aria-pressed={selected === key} data-dialog-focus={key === "find" || undefined} onClick={() => setSelected(key)}>{topics[key].name}</button>)}</nav>
      <section aria-label={topic.name}>
        {selected === "find" && <p>在「清单分组」勾选多个组，可同时查看这些组的配件。点「全选展示」可查看所有分组，保留搜索词和部件类别。「全部机型」按大类汇总，每个 PN 只计一次。</p>}
        {selected === "manage" && <p>勾选一个或多个 PN，点「设置分组」新建组、加入已有组或恢复自动分类。分组只对当前机型生效，同组的配件仍需逐项核对适用性。</p>}
        <ol>{topic.steps.map(step => <li key={step}>{step}</li>)}</ol>
        <figure><a href={images[selected]} target="_blank" rel="noopener noreferrer" aria-label={`打开${topic.name}标注原图（新窗口）`}>
          <img src={images[selected]} alt={`${topic.name}的浏览器实拍，图中编号对应上方步骤`} /></a>
          <figcaption>点击截图可查看原图</figcaption></figure>
      </section>
    </div>
  </Dialog>;
}
