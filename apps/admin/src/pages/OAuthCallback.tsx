/* 管理台 OIDC 回调:换本地会话并回到管理台;缺粗角色明确提示。 */

import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { api } from "@kongming/api-client/api";
import { useAuth } from "@kongming/api-client/auth-store";
import { ErrorAlert } from "@kongming/ui/error-alert";

export default function OAuthCallback() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const acceptTokens = useAuth((s) => s.acceptTokens);
  const code = params.get("code") ?? "";
  const state = params.get("state") ?? "";
  // 非法参数态渲染期推导;异步失败仍走 setError(.catch 是合规异步位)
  const invalid = !code || !state;
  const [asyncError, setAsyncError] = useState<string | null>(null);
  const called = useRef(false);

  useEffect(() => {
    // StrictMode 双挂载会重放副作用;state 只能消费一次
    if (called.current) return;
    called.current = true;
    if (invalid) return;
    void (async () => {
      try {
        const pair = await api.post<{
          access_token: string;
          refresh_token: string;
          token_type?: string;
        }>("/admin-auth/keycloak/callback", { code, state });
        await acceptTokens({ ...pair, token_type: pair.token_type ?? "Bearer" });
        void navigate("/", { replace: true });
      } catch (e) {
        setAsyncError(e instanceof Error ? e.message : "登录失败");
      }
    })();
  }, [params, acceptTokens, navigate, invalid, code, state]);

  const error = invalid ? "回调缺少 code/state,请重新登录。" : asyncError;

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4">
      <div className="w-full max-w-sm">
        {error ? <ErrorAlert text={error} /> : <p className="text-center text-sm">正在完成登录…</p>}
      </div>
    </div>
  );
}
