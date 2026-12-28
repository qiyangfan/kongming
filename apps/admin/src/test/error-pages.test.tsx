// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { MemoryRouter } from "react-router";

import { configureAuthBase } from "@kongming/api-client/api";
import type { MeOut } from "@kongming/api-client/api";
import { useAuth } from "@kongming/api-client/auth-store";
import { ForbiddenPage, NotFoundPage } from "@kongming/ui/error-pages";

afterEach(() => {
  configureAuthBase("/auth");
  useAuth.setState({ user: null });
});

function setPermissions(perm_codes: string[]): void {
  useAuth.setState({
    user: { perm_codes } as MeOut,
  });
}

describe("共享错误页", () => {
  it("管理台返回第一个有权限的管理入口", () => {
    configureAuthBase("/admin-auth");
    setPermissions(["system:audit:view"]);

    render(
      <MemoryRouter>
        <NotFoundPage />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "回到审计" })).toHaveAttribute("href", "/audit");
  });

  it("管理台没有可访问入口时返回登录页", () => {
    configureAuthBase("/admin-auth");
    setPermissions([]);

    render(
      <MemoryRouter>
        <ForbiddenPage />
      </MemoryRouter>,
    );

    expect(screen.getByRole("link", { name: "前往登录" })).toHaveAttribute("href", "/login");
  });
});
