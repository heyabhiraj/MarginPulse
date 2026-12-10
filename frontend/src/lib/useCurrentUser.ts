"use client";

import { useEffect, useState } from "react";

import { useShellUser } from "../components/AppShell";
import { me } from "./api";
import type { Me } from "./types";

/**
 * The signed-in user: the shell's identity, or `/auth/me` when a screen is rendered on its own (tests). Role
 * gates fail safe (R-41): until this resolves — or when it has no `role` — treat the user as not a finance admin.
 */
export function useCurrentUser(): Me | null {
  const shellUser = useShellUser();
  const [own, setOwn] = useState<Me | null>(null);
  useEffect(() => {
    if (shellUser) return;
    let live = true;
    me()
      .then((user) => {
        if (live) setOwn(user);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [shellUser]);
  return shellUser ?? own;
}

export const isFinanceAdmin = (user: Me | null | undefined) => user?.role === "finance_admin";
