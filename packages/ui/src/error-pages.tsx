/* 品牌化错误页:403(无权限)与 404(未知路由),均带返回对话首页出口。 */

import { Compass, ShieldOff } from "lucide-react";
import { Link } from "react-router";

import { Button } from "@kongming/ui/button";
import { getAuthBase } from "@kongming/api-client/api";
import { useAuth } from "@kongming/api-client/auth-store";
import { visibleAdminNav } from "@kongming/api-client/admin-nav";
import { visibleNav } from "@kongming/api-client/nav";

/** 根据当前应用和权限选出错误页的返回入口。 */
function useHomeDestination(): { path: string; label: string } {
  const { user } = useAuth();
  if (getAuthBase() === "/admin-auth") {
    const item = visibleAdminNav(user)[0];
    return item
      ? { path: item.to, label: `回到${item.label}` }
      : { path: "/login", label: "前往登录" };
  }
  const item = visibleNav(user)[0];
  return item
    ? { path: item.to, label: `回到${item.label}` }
    : { path: "/login", label: "前往登录" };
}

function ErrorShell({
  icon: Icon,
  title,
  hint,
}: {
  icon: typeof ShieldOff;
  title: string;
  hint: string;
}) {
  const home = useHomeDestination();
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-background px-6 text-center">
      <Icon className="size-12 text-primary" aria-hidden />
      <h1 className="text-2xl font-semibold tracking-wide text-foreground">
        {title}
      </h1>
      <p className="max-w-sm text-sm text-muted-foreground">{hint}</p>
      <Button asChild variant="outline" className="mt-2">
        <Link to={home.path}>{home.label}</Link>
      </Button>
    </div>
  );
}

export function ForbiddenPage() {
  return (
    <ErrorShell
      icon={ShieldOff}
      title="此路不通"
      hint="当前账号没有进入此处的权限。如需开通,请联系管理员或返回可访问页面。"
    />
  );
}

export function NotFoundPage() {
  return (
    <ErrorShell
      icon={Compass}
      title="未见此处"
      hint="此地址不存在。请检查地址,或返回可访问页面。"
    />
  );
}
