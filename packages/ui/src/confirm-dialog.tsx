import * as React from "react";
import { Loader2 } from "lucide-react";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@kongming/ui/alert-dialog";
import { Button } from "@kongming/ui/button";

/** 统一删除确认框：受控开合、pending 期间禁用并忽略关闭、错误行单点收敛。 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  error,
  pending = false,
  confirmText = "确认删除",
  pendingText = "处理中…",
  cancelText = "再想想",
  onConfirm,
}: {
  open: boolean;
  /** pending 期间忽略关闭请求，避免请求在途时框被意外关掉。 */
  onOpenChange: (open: boolean) => void;
  title: React.ReactNode;
  description?: React.ReactNode;
  /** 删除请求失败时的错误文案，空串不显示。 */
  error?: string | undefined;
  pending?: boolean;
  confirmText?: string;
  /** 请求在途时按钮展示的文案(如审批场景用「处理中…」)。 */
  pendingText?: string;
  cancelText?: string;
  onConfirm: () => void;
}) {
  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (pending) return;
        onOpenChange(next);
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description ? (
            <AlertDialogDescription>{description}</AlertDialogDescription>
          ) : null}
        </AlertDialogHeader>
        {error ? (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>{cancelText}</AlertDialogCancel>
          <Button
            variant="destructive"
            disabled={pending}
            onClick={onConfirm}
          >
            {pending ? <Loader2 className="animate-spin" aria-hidden /> : null}
            {pending ? pendingText : confirmText}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
