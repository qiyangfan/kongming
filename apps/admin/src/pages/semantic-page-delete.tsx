/* 语义层删除确认与删除失败回显(失败时 id 清空,靠回显框单独呈现原因)。 */

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@kongming/ui/alert-dialog";
import { ConfirmDialog } from "@kongming/ui/confirm-dialog";
import type { SemanticDeleteTarget } from "./semantic-page-data";

export function SemanticDeleteDialogs({
  target,
  pending,
  onChange,
  onConfirm,
}: {
  target: SemanticDeleteTarget | null;
  pending: boolean;
  onChange: (t: SemanticDeleteTarget | null) => void;
  onConfirm: (t: SemanticDeleteTarget) => void;
}) {
  const kindText = target?.kind === "rel" ? "表关系" : "指标";
  return (
    <>
      {/* 删除受控确认,失败行内回显 */}
      <ConfirmDialog
        open={target !== null && target.id !== ""}
        onOpenChange={(open) => {
          if (!open) onChange(null);
        }}
        title={
          <>
            删除{kindText}「{target?.name}」?
          </>
        }
        description={`删除后,AI 生成回答时不再参考该${target?.kind === "rel" ? "表关联" : "指标口径"}。`}
        error={target?.error ?? ""}
        pending={pending}
        confirmText="删除"
        onConfirm={() => {
          if (!target || !target.id) return;
          onConfirm(target);
        }}
      />

      {/* 删除失败回显框:错误时 id 已清空,靠 open 条件保持可见 */}
      <AlertDialog
        open={target !== null && target.id === "" && !!target.error}
        onOpenChange={(open) => {
          if (!open) onChange(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除失败</AlertDialogTitle>
            <AlertDialogDescription>{target?.error}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>知道了</AlertDialogCancel>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
