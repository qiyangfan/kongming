import type { components, operations } from "./api-types.gen";
import { api } from "./api";

type TagIn = components["schemas"]["TagIn"];
type RuleIn = components["schemas"]["RuleIn"];
type StatusIn = components["schemas"]["StatusIn"];
type TagsOut = operations["list_tags_system_datasource__datasource_key__column_policy_tags_get"]["responses"][200]["content"]["application/json"];
type RulesOut = operations["list_rules_system_datasource__datasource_key__column_policy_rules_get"]["responses"][200]["content"]["application/json"];
type CreatedId = operations["save_rule_system_datasource__datasource_key__column_policy_rules_post"]["responses"][201]["content"]["application/json"];
export type ColumnPolicyTag = TagsOut[number];
export type ColumnPolicyRule = RulesOut[number];

const base = (datasourceKey: string) =>
  `/system/datasource/${encodeURIComponent(datasourceKey)}/column-policy`;
const tenantQuery = (tenantId: string) => `tenant_id=${encodeURIComponent(tenantId)}`;

export const columnPolicyApi = {
  tags: (datasourceKey: string, tenantId: string) =>
    api.get<TagsOut>(`${base(datasourceKey)}/tags?${tenantQuery(tenantId)}`),
  saveTag: (datasourceKey: string, body: TagIn) =>
    api.put<void>(`${base(datasourceKey)}/tags`, body),
  deleteTag: (datasourceKey: string, tagId: string, tenantId: string) =>
    api.delete<void>(`${base(datasourceKey)}/tags/${encodeURIComponent(tagId)}?${tenantQuery(tenantId)}`),
  rules: (datasourceKey: string, tenantId: string) =>
    api.get<RulesOut>(`${base(datasourceKey)}/rules?${tenantQuery(tenantId)}`),
  saveRule: (datasourceKey: string, body: RuleIn) =>
    api.post<CreatedId>(`${base(datasourceKey)}/rules`, body),
  updateRule: (datasourceKey: string, ruleId: string, body: RuleIn) =>
    api.put<void>(`${base(datasourceKey)}/rules/${encodeURIComponent(ruleId)}`, body),
  setRuleStatus: (datasourceKey: string, ruleId: string, body: StatusIn) =>
    api.put<void>(`${base(datasourceKey)}/rules/${encodeURIComponent(ruleId)}/status`, body),
  deleteRule: (datasourceKey: string, ruleId: string, tenantId: string) =>
    api.delete<void>(`${base(datasourceKey)}/rules/${encodeURIComponent(ruleId)}?${tenantQuery(tenantId)}`),
};
