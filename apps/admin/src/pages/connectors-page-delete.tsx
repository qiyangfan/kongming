/* 连接器删除确认:硬删并从工具注入集移除。 */

import { ConfirmDialog } from "@kongming/ui/confirm-dialog";
import type { ConnectorOut } from "@kongming/api-client/connector-api";

export function ConnectorDeleteDialog({
  target,
  error,
  pending,
  onClose,
  onConfirm,
}: {
  target: ConnectorOut | null;
  error: string;
  pending: boolean;
  onClose: () => void;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={target !== null}
      onOpenChange={(o) => {
        if (!o) onClose();
      }}
      title={<>删除连接器「{target?.name}」?</>}
      description="删除后该工具即时从注入集消失,Agent 调用立即失效;删除为硬删并落操作审计。此操作不可恢复。"
      error={error}
      pending={pending}
      onConfirm={onConfirm}
    />
  );
}
