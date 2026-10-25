import { SyncOutlined } from "@ant-design/icons";
import "./BackgroundRefreshIndicator.css";

/** 轮询只改变保留位内的可见状态，不增加摘要高度，也不触发实时播报。 */
export default function BackgroundRefreshIndicator({ active }: { active: boolean }) {
  return <span className="background-refresh" style={{ visibility: active ? "visible" : "hidden" }} title="正在更新库存与商品资料">
    <SyncOutlined spin={active} aria-hidden="true" /><span>更新中</span>
  </span>;
}
