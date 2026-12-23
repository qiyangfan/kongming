import type { ReactNode } from "react";

import { Button } from "@kongming/ui/button";
import { Input } from "@kongming/ui/input";
import { Label } from "@kongming/ui/label";
import { Textarea } from "@kongming/ui/textarea";

export function ColumnRuleEditor({
  name,
  setName,
  json,
  setJson,
  complexity,
  setComplexity,
  inLimit,
  setInLimit,
  editing,
  pending,
  onSave,
  onCancel,
}: {
  name: string;
  setName: (value: string) => void;
  json: string;
  setJson: (value: string) => void;
  complexity: string;
  setComplexity: (value: string) => void;
  inLimit: string;
  setInLimit: (value: string) => void;
  editing: boolean;
  pending: boolean;
  onSave: () => void;
  onCancel: () => void;
}) {
  return (
    <>
      <Field label="规则名称">
        <Input value={name} onChange={(event) => setName(event.target.value)} />
      </Field>
      <Field label="引擎规则 JSON">
        <Textarea
          className="min-h-32 font-mono text-xs"
          value={json}
          onChange={(event) => setJson(event.target.value)}
        />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="SQL 复杂度上限（可留空）">
          <Input
            type="number"
            min="1"
            max="2147483647"
            value={complexity}
            onChange={(event) => setComplexity(event.target.value)}
          />
        </Field>
        <Field label="IN 列表上限（可留空）">
          <Input
            type="number"
            min="1"
            max="2147483647"
            value={inLimit}
            onChange={(event) => setInLimit(event.target.value)}
          />
        </Field>
      </div>
      <Button disabled={pending || !name.trim()} onClick={onSave}>
        {editing ? "保存修改" : "新增规则"}
      </Button>
      {editing && (
        <Button variant="outline" disabled={pending} onClick={onCancel}>
          取消编辑
        </Button>
      )}
    </>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Label className="flex-col items-stretch gap-1">
      {label}
      {children}
    </Label>
  );
}
