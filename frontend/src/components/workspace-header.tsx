"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { Brand } from "@/components/site-header";
import { ThemeControl } from "@/components/theme-control";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const links = [["/chat", "Chat"], ["/discover", "Discover"], ["/profile", "Profile"], ["/settings", "Settings"]];

export function WorkspaceHeader() {
  const path = usePathname();
  const client = useQueryClient();
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");

  async function logout() {
    setPending(true);
    setNotice("");
    try {
      await api.logout();
      client.clear();
      window.location.replace("/login");
    } catch {
      setNotice("Could not sign out. Please try again.");
      setPending(false);
    }
  }

  return (
    <header className="border-b bg-card">
      <div className="mx-auto flex max-w-[1320px] flex-wrap items-center gap-x-5 gap-y-2 px-4 py-3 sm:px-8">
        <Brand />
        <nav aria-label="Workspace" className="order-last flex w-full flex-wrap gap-1 sm:order-none sm:w-auto">
          {links.map(([href, label]) => (
            <Link key={href} href={href} aria-current={path === href || path.startsWith(href + "/") ? "page" : undefined}
              className={cn("rounded-md px-3 py-2 text-sm font-medium text-muted-foreground hover:bg-muted",
                (path === href || path.startsWith(href + "/")) && "bg-secondary text-secondary-foreground")}>
              {label}
            </Link>
          ))}
        </nav>
        <div className="ml-auto flex items-center gap-1">
          <ThemeControl />
          <Button variant="ghost" size="sm" onClick={() => void logout()} disabled={pending}>
            {pending ? "Signing out…" : "Sign out"}
          </Button>
        </div>
      </div>
      {notice ? <p role="alert" className="px-4 pb-2 text-sm text-destructive">{notice}</p> : null}
    </header>
  );
}
