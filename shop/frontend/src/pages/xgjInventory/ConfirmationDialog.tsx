import { Alert, Modal, Typography } from "antd";
import { ListingPhotos } from "./ListingPhotos";
import type { ListingConfirmation } from "./model";

export function ConfirmationDialog({ confirmation, enabled, changed, cancel, submit }: {
  confirmation: ListingConfirmation;
  enabled: boolean;
  changed: boolean;
  cancel: () => void;
  submit: () => void;
}) {
  const bulk = confirmation.skipped !== undefined;
  const count = confirmation.operations.length;
  return (
    <Modal open title={confirmation.title} okText={confirmation.label} cancelText="取消" onCancel={cancel} onOk={submit}
      okButtonProps={{ disabled: !enabled || changed, danger: confirmation.operations[0].action === "delist" }}>
      {changed && <Alert showIcon type="warning" message="库存或挂牌信息已变化，请取消后重新确认" />}
      {bulk && <Typography.Paragraph>
        本次提交 {count} 项{confirmation.skipped ? `，另有 ${confirmation.skipped} 项不符合本次操作条件` : ""}
      </Typography.Paragraph>}
      <ul className="xgj-listing-operation-list">
        {confirmation.operations.map((operation) => <li key={operation.key}>
          <Typography.Paragraph strong>{operation.product}</Typography.Paragraph>
          {operation.input.shop && <Typography.Text>店铺 · {operation.input.shop}</Typography.Text>}
          {operation.detail && <Typography.Paragraph>{operation.detail}</Typography.Paragraph>}
          {operation.preview && <div className="xgj-batch-preview">
            {operation.action === "publish" && operation.input.mode === "relist" &&
              <Typography.Paragraph type="secondary">重新上架原商品，沿用已保存的图文</Typography.Paragraph>}
            <Typography.Paragraph strong>{operation.preview.title}</Typography.Paragraph>
            <Typography.Paragraph className="xgj-listing-description-preview">{operation.preview.description}</Typography.Paragraph>
            <ListingPhotos images={operation.preview.images} product={operation.product} size={38} />
          </div>}
          {!operation.preview && operation.action !== "delist" && operation.input.description !== undefined &&
            <Typography.Paragraph className="xgj-listing-description-preview">{operation.input.description}</Typography.Paragraph>}
        </li>)}
        {confirmation.skipReasons?.map((reason, index) => <li key={index}><Typography.Text type="warning">跳过 · {reason}</Typography.Text></li>)}
      </ul>
      {confirmation.requestId && <Typography.Text type="secondary">收到批次回执后可关闭页面，后台将逐项执行。稍后可在「我的批次」核对结果。</Typography.Text>}
    </Modal>
  );
}
