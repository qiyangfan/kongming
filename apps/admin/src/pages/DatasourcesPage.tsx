/* 管理数据源：支持分页、搜索、创建、编辑、启停、删除和连接测试。编辑密码留空时沿用已保存的凭证；行级过滤依赖目标库的 create_by 列，注册账号应使用只读账号。 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { Button } from "@kongming/ui/button";
import { Input } from "@kongming/ui/input";
import { Pagination } from "@kongming/ui/pagination";
import { PageHeader } from "@kongming/ui/page-header";
import { ErrorAlert } from "@kongming/ui/error-alert";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@kongming/ui/select";
import {
  datasourceApi,
  type DatasourceItemOut,
  type TestConnectionOut,
} from "@kongming/api-client/datasource-api";
import { systemApi } from "@kongming/api-client/system-api";

import {
  DatasourceFormDialog,
  EMPTY_DATASOURCE_FORM,
  formFromDatasource,
  validateDatasourceForm,
  type DatasourceForm,
} from "./datasource-form-dialog";
import { DeleteDatasourceDialog, DatasourcesTable } from "./datasources-table";
import { ColumnPolicyDialog } from "./ColumnPolicyDialog";
import { useDatasourceMutations } from "./datasources-mutations";

const PAGE_SIZE = 10;

export default function DatasourcesPage() {
  const [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState("");
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState<DatasourceItemOut | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<DatasourceForm>(EMPTY_DATASOURCE_FORM);
  const [formError, setFormError] = useState("");
  const [deleting, setDeleting] = useState<DatasourceItemOut | null>(null);
  const [policies, setPolicies] = useState<PolicyDatasource | null>(null);

  const [testResult, setTestResult] = useState<TestConnectionOut | null>(null);
  const [toggleId, setToggleId] = useState<string | null>(null);
  const [toggleError, setToggleError] = useState("");

  const raw = useQuery({
    queryKey: ["admin", "datasources", page, search],
    queryFn: () => datasourceApi.page(page, PAGE_SIZE, search),
  });
  // 租户下拉(创建时显式指定归属;复用租户只读清单)
  const tenants = useQuery({ queryKey: ["admin", "tenants"], queryFn: systemApi.listTenants });

  // 越界自愈:删除末页条目/过滤后总页数收缩时,钳回最后有效页;
  // 钳制页由补拉查询承载,原始键不随 total 变化,避免「键↔total」循环振荡
  const total = raw.data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const effectivePage = Math.min(page, pageCount);
  const clamped = effectivePage !== page;
  const fixed = useQuery({
    queryKey: ["admin", "datasources", effectivePage, search],
    queryFn: () => datasourceApi.page(effectivePage, PAGE_SIZE, search),
    enabled: clamped,
  });
  const data = clamped ? fixed.data : raw.data;
  const isPending = clamped ? fixed.isPending : raw.isPending;

  const mutations = useDatasourceMutations({
    form,
    editing,
    deleting,
    onFormError: setFormError,
    onCreated: () => setCreating(false),
    onUpdated: () => setEditing(null),
    onDeletingChange: setDeleting,
    onToggleState: (id, error) => {
      setToggleId(id);
      setToggleError(error);
    },
    onToggleError: setToggleError,
    onTestResult: setTestResult,
  });
  const { create, update, toggle, remove, testConn } = mutations;

  const openCreate = () => {
    setForm({ ...EMPTY_DATASOURCE_FORM, tenantId: tenants.data?.[0]?.id ?? "" });
    setFormError("");
    setTestResult(null);
    setCreating(true);
  };

  const openEdit = (item: DatasourceItemOut) =>
    prepareDatasourceEdit({ item, setForm, setFormError, setTestResult, setEditing });

  const closeForm = () => closeDatasourceForm(setCreating, setEditing);

  const submit = () =>
    submitDatasource({
      form,
      creating,
      setFormError,
      create: create.mutate,
      update: update.mutate,
    });

  return (
    <div className="space-y-3">
      <DatasourceHeader
        tenants={tenants.data ?? []}
        onOpenDefault={(tenant) =>
          setPolicies({
            datasource_key: "default",
            tenant_id: tenant.id,
            name: "默认数据源",
            tenant_name: tenant.tenant_name,
          })
        }
        onRegister={openCreate}
      />
      <DatasourceSearch
        keyword={keyword}
        setKeyword={setKeyword}
        onSearch={() => {
          setPage(1);
          setSearch(keyword.trim());
        }}
      />

      {raw.isError && <ErrorAlert text={`数据源列表加载失败:${raw.error.message}`} />}

      <DatasourceListing
        rows={data?.items ?? []}
        isPending={isPending}
        togglePending={toggle.isPending}
        toggleId={toggleId}
        toggleError={toggleError}
        onToggle={(item) => toggle.mutate(item)}
        onEdit={openEdit}
        onPolicies={setPolicies}
        onDelete={setDeleting}
        page={effectivePage}
        pageCount={pageCount}
        total={total}
        onPageChange={setPage}
      />

      <DatasourceEditor
        open={creating || editing !== null}
        onClose={closeForm}
        creating={creating}
        form={form}
        setForm={setForm}
        formError={formError}
        tenantOptions={(tenants.data ?? []).map((t) => ({
          id: t.id,
          label: `${t.tenant_name}(${t.tenant_key})`,
        }))}
        testResult={testResult}
        testing={testConn.isPending}
        saving={create.isPending || update.isPending}
        onTest={() => {
          setTestResult(null);
          testConn.mutate();
        }}
        onSubmit={submit}
      />

      <ColumnPolicyDialog datasource={policies} onClose={() => setPolicies(null)} />
      <DeleteDatasourceDialog
        deleting={deleting}
        onClose={() => setDeleting(null)}
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() => remove.mutate()}
      />
    </div>
  );
}

type PolicyDatasource = {
  datasource_key: string;
  tenant_id: string;
  name: string;
  tenant_name: string;
};
type TenantOption = { id: string; tenant_key: string; tenant_name: string };

function DatasourceListing({
  rows,
  isPending,
  togglePending,
  toggleId,
  toggleError,
  onToggle,
  onEdit,
  onPolicies,
  onDelete,
  page,
  pageCount,
  total,
  onPageChange,
}: {
  rows: DatasourceItemOut[];
  isPending: boolean;
  togglePending: boolean;
  toggleId: string | null;
  toggleError: string;
  onToggle: (item: DatasourceItemOut) => void;
  onEdit: (item: DatasourceItemOut) => void;
  onPolicies: (item: PolicyDatasource) => void;
  onDelete: (item: DatasourceItemOut) => void;
  page: number;
  pageCount: number;
  total: number;
  onPageChange: (page: number) => void;
}) {
  return (
    <>
      <DatasourcesTable
        rows={rows}
        isPending={isPending}
        togglePending={togglePending}
        toggleId={toggleId}
        toggleError={toggleError}
        onToggle={onToggle}
        onEdit={onEdit}
        onPolicies={onPolicies}
        onDelete={onDelete}
      />
      <Pagination page={page} pageCount={pageCount} total={total} onPageChange={onPageChange} />
    </>
  );
}

type TenantLabel = { id: string; label: string };

function DatasourceEditor({
  open,
  onClose,
  creating,
  form,
  setForm,
  formError,
  tenantOptions,
  testResult,
  testing,
  saving,
  onTest,
  onSubmit,
}: {
  open: boolean;
  onClose: () => void;
  creating: boolean;
  form: DatasourceForm;
  setForm: (form: DatasourceForm) => void;
  formError: string;
  tenantOptions: TenantLabel[];
  testResult: TestConnectionOut | null;
  testing: boolean;
  saving: boolean;
  onTest: () => void;
  onSubmit: () => void;
}) {
  return (
    <DatasourceFormDialog
      open={open}
      onClose={onClose}
      creating={creating}
      form={form}
      setForm={setForm}
      formError={formError}
      tenantOptions={tenantOptions}
      testResult={testResult}
      testing={testing}
      saving={saving}
      onTest={onTest}
      onSubmit={onSubmit}
    />
  );
}

function DatasourceHeader({
  tenants,
  onOpenDefault,
  onRegister,
}: {
  tenants: TenantOption[];
  onOpenDefault: (tenant: TenantOption) => void;
  onRegister: () => void;
}) {
  const [tenantId, setTenantId] = useState("");
  return (
    <PageHeader
      title="数据源"
      description="外部数据库连接的注册与管理;支持连通性测试与启停。"
      actions={
        <DatasourceActions
          tenants={tenants}
          tenantId={tenantId || tenants[0]?.id || ""}
          onTenantChange={setTenantId}
          onOpenDefault={onOpenDefault}
          onRegister={onRegister}
        />
      }
    />
  );
}

/** 提供默认数据源的租户选择和数据源注册入口。 */
function DatasourceActions({
  tenants,
  tenantId,
  onTenantChange,
  onOpenDefault,
  onRegister,
}: {
  tenants: TenantOption[];
  tenantId: string;
  onTenantChange: (id: string) => void;
  onOpenDefault: (tenant: TenantOption) => void;
  onRegister: () => void;
}) {
  const tenant = tenants.find((item) => item.id === tenantId);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select value={tenantId} onValueChange={onTenantChange}>
        <SelectTrigger aria-label="默认数据源租户" className="w-48">
          <SelectValue placeholder="选择租户" />
        </SelectTrigger>
        <SelectContent>
          {tenants.map((item) => (
            <SelectItem key={item.id} value={item.id}>
              {item.tenant_name}({item.tenant_key})
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Button
        size="sm"
        variant="outline"
        disabled={!tenant}
        onClick={() => tenant && onOpenDefault(tenant)}
      >
        默认数据源列规则
      </Button>
      <Button size="sm" onClick={onRegister}>
        注册数据源
      </Button>
    </div>
  );
}

function prepareDatasourceEdit({
  item,
  setForm,
  setFormError,
  setTestResult,
  setEditing,
}: {
  item: DatasourceItemOut;
  setForm: (form: DatasourceForm) => void;
  setFormError: (error: string) => void;
  setTestResult: (result: TestConnectionOut | null) => void;
  setEditing: (item: DatasourceItemOut | null) => void;
}) {
  setForm(formFromDatasource(item));
  setFormError("");
  setTestResult(null);
  setEditing(item);
}

function closeDatasourceForm(
  setCreating: (creating: boolean) => void,
  setEditing: (item: DatasourceItemOut | null) => void,
) {
  setCreating(false);
  setEditing(null);
}

function submitDatasource({
  form,
  creating,
  setFormError,
  create,
  update,
}: {
  form: DatasourceForm;
  creating: boolean;
  setFormError: (error: string) => void;
  create: () => void;
  update: () => void;
}) {
  setFormError("");
  const error = validateDatasourceForm(form, creating);
  if (error) return setFormError(error);
  if (creating) create();
  else update();
}

/** 搜索框:回车或点按钮都按当前关键字查询(由调用方重置到第一页)。 */
function DatasourceSearch({
  keyword,
  setKeyword,
  onSearch,
}: {
  keyword: string;
  setKeyword: (value: string) => void;
  onSearch: () => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <Input
        value={keyword}
        onChange={(e) => setKeyword(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") onSearch();
        }}
        placeholder="搜索数据源键/名称,回车确认"
        className="max-w-64"
      />
      <Button variant="outline" size="sm" onClick={onSearch}>
        搜索
      </Button>
    </div>
  );
}
