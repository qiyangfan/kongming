/** 双 SPA 入口共享的路由骨架:懒加载 Suspense 包装与 QueryClient 工厂。 */

import { QueryClient } from "@tanstack/react-query";
import { Suspense, type ReactNode } from "react";

import { Skeleton } from "./skeleton";

export function RouteSuspenseFallback() {
  return (
    <div className="p-4">
      <Skeleton className="h-96 w-full" />
    </div>
  );
}

/** 路由级 Suspense 统一包装,骨架固定复用 RouteSuspenseFallback。 */
export function withRouteSuspense(node: ReactNode): ReactNode {
  return <Suspense fallback={<RouteSuspenseFallback />}>{node}</Suspense>;
}

/** QueryClient 工厂:不重试 4xx;401 已由令牌刷新处理,网络错误和 5xx 最多重试两次。 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: (failureCount, error) => {
          const status = (error as Error & { status?: number }).status;
          if (status !== undefined && status < 500) return false;
          return failureCount < 2;
        },
      },
    },
  });
}
