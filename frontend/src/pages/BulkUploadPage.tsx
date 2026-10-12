import SharedIntakePanel from "../components/SharedIntakePanel";
import { UploadBoundary } from "../uploads/GlobalUploadProvider";
import { InboxBoard } from "./InboxPage";
export default function BulkUploadPage() {
  return <UploadBoundary><div className="page-header"><div><h1>批量上传图片</h1><div className="sub">先收妥照片，再归到 PN；拍照、归类和补资料可以分工完成。</div></div></div><SharedIntakePanel /><InboxBoard compact /></UploadBoundary>;
}
