import { useLayoutEffect, useRef, useState } from "react";
import { App, Input, Modal, Space } from "antd";
import { voidReturnReceipt, type ReturnReceipt } from "../../../../api/maintenanceOperations";
import { isPanelAccessError } from "../panelAccess";
import { readError } from "../panelUtils";
import { fmtQty } from "./receiptFormat";

interface VoidProps {
  receipt: ReturnReceipt;
  canContinue: () => boolean;
  denyProject: () => void;
  onClose: () => void;
  onChanged: () => Promise<boolean>;
}

export function ReceiptVoidDialog({ receipt, canContinue, denyProject, onClose, onChanged }: VoidProps) {
  const { message } = App.useApp();
  const [voidReason, setVoidReason] = useState("");
  const [voiding, setVoiding] = useState(false);

  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const confirmVoid = async () => {
    if (voiding || !voidReason.trim() || !canContinue()) return;
    setVoiding(true);
    try {
      await voidReturnReceipt(receipt.receipt_id, {
        version: receipt.version,
        reason: voidReason.trim(),
      });
      if (!mounted.current || !canContinue()) return;
      message.success("返还记录已作废，不再计入统计");
      onClose();
      await onChanged();
    } catch (err) {
      if (!mounted.current || !canContinue()) return;
      if (isPanelAccessError(err)) denyProject();
      else message.error(readError(err, "作废失败，请刷新后重试"));
    } finally {
      setVoiding(false);
    }
  };

  return (
    <Modal open title={`作废返还记录（${receipt.pn} × ${fmtQty(receipt.qty)}）`}
      maskClosable={!voiding} closable={!voiding} keyboard={!voiding}
      cancelButtonProps={{ disabled: voiding }}
      confirmLoading={voiding}
      okText="确认作废"
      okButtonProps={{ danger: true, disabled: !voidReason.trim() }}
      cancelText="取消"
      onCancel={onClose}
      onOk={() => { void confirmVoid(); }}
    >
      <Space direction="vertical" style={{ width: "100%" }}>
        <span style={{ fontSize: 12, color: "rgba(0,0,0,.55)" }}>
          作废后该记录退出项目/需求单的全部有效统计；历史与审计保留，可追溯。
        </span>
        <Input.TextArea
          value={voidReason}
          onChange={(event) => setVoidReason(event.target.value)}
          placeholder="作废原因（必填），如：重复登记 / 数量录入错误"
          rows={2}
          autoFocus
        />
      </Space>
    </Modal>
  );
}
