import { Link } from "react-router-dom";
import SharedIntakePanel from "../components/SharedIntakePanel";
import { UploadBoundary } from "../uploads/GlobalUploadProvider";
import { InboxBoard } from "./InboxPage";
export default function PhoneCapturePage() {
  return <UploadBoundary><div className="phone-capture-page"><div className="page-header"><div><h1>拍照归图</h1><div className="sub">知道 PN 可直接选；不知道也可先拍，同事稍后接手归类。</div></div></div><SharedIntakePanel phone /><InboxBoard compact /><p className="legacy-capture-link"><Link to="/m/capture/legacy">查看升级前本机未完成的贴码照片</Link></p></div></UploadBoundary>;
}
