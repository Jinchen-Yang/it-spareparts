import type { PnUploadItem } from "./PnUploadQueue";

export function uploadStageLabel(item: PnUploadItem) {
  switch (item.stage) {
    case "queued": return item.uploaded ? "等待确认" : "等待上传";
    case "preparing": return "处理照片中";
    case "paused": return "已暂停";
    case "waiting_cloud": return "等待云服务恢复";
    case "signing": return "准备上传";
    case "uploading": return `上传中 ${item.progress}%`;
    case "registering": return item.intake ? "文件已传完，提交收件箱" : "已上传，正在确认归档";
    case "receiving": return "服务器接收中，尚未确认保存";
    case "done": if (item.intake) return item.inbox?.status === "assigned" ? "已归入 PN 图集" : item.inbox?.status === "assigning" ? "共享已保存，后台归档中" : "共享已保存，等待归类"; return item.restored ? "已恢复到图集" : "已加入图集";
    case "duplicate": return "已有同图，已合并";
    case "failed": return item.uploaded ? "已上传，归档待重试" : "上传失败";
    case "cancelled": return "已取消";
  }
}

