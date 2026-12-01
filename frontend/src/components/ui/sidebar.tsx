"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import {
  LayoutDashboard,
  FlaskConical,
  Bot,
  Database,
  ClipboardList,
  FileText,
  BarChart3,
  Settings,
  Shield,
  ChevronLeft,
  ChevronRight,
  Plus,
  ShieldCheck,
  Code2,
  Network,
  Activity,
  Bug,
  Scale,
  Brain,
} from "lucide-react";

const navigationGroups = [
  {
    name: "Workspace",
    items: [{ name: "Dashboard", href: "/dashboard", icon: LayoutDashboard }],
  },
  {
    name: "Evaluation",
    items: [
      { name: "Test Suites", href: "/suites", icon: FlaskConical },
      { name: "Target Agents", href: "/agents", icon: Bot },
      { name: "Evaluation Runs", href: "/runs", icon: ClipboardList },
      { name: "Model Comparison", href: "/compare", icon: Scale },
      { name: "RAG Evaluation", href: "/rag", icon: Brain },
    ],
  },
  {
    name: "Security",
    items: [
      { name: "Red Teaming", href: "/redteam", icon: Bug },
      { name: "Guardrails", href: "/guardrails", icon: ShieldCheck },
      { name: "Model Security", href: "/security", icon: Shield },
      { name: "Code Scanning", href: "/code-scan", icon: Code2 },
      { name: "MCP Proxy", href: "/mcp", icon: Network },
    ],
  },
  {
    name: "Operations",
    items: [
      { name: "Monitoring", href: "/monitoring", icon: Activity },
      { name: "Baselines", href: "/baselines", icon: Database },
      { name: "Reviews", href: "/reviews", icon: Shield },
      { name: "Reports", href: "/reports", icon: FileText },
      { name: "Analytics", href: "/analytics", icon: BarChart3 },
    ],
  },
  {
    name: "Administration",
    items: [{ name: "Settings", href: "/settings", icon: Settings }],
  },
];

interface SidebarProps {
  isCollapsed: boolean;
  onToggle: () => void;
  isMobileOpen?: boolean;
  onCloseMobile?: () => void;
  className?: string;
}

export const Sidebar: React.FC<SidebarProps> = ({
  isCollapsed,
  onToggle,
  isMobileOpen = false,
  onCloseMobile,
  className,
}) => {
  const pathname = usePathname();

  return (
    <aside
      className={cn(
        "fixed left-0 top-0 z-50 flex h-dvh flex-col border-r border-border/80 bg-card/95 shadow-xl shadow-slate-950/5 backdrop-blur transition-all duration-200 lg:shadow-none",
        "lg:translate-x-0",
        isCollapsed ? "lg:w-[4.5rem]" : "lg:w-64",
        "w-64",
        isMobileOpen ? "translate-x-0" : "-translate-x-full lg:translate-x-0",
        className
      )}
      aria-label="Sidebar"
    >
      <div className="flex h-16 shrink-0 items-center justify-between border-b border-border/80 px-3">
        <Link href="/dashboard" className="flex min-w-0 items-center gap-3" onClick={onCloseMobile}>
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-sm">
            <Shield className="h-5 w-5" />
          </div>
          <span className={cn("min-w-0", isCollapsed && "lg:hidden")}>
            <span className="block text-sm font-bold tracking-wide">ARTEF</span>
            <span className="block text-[10px] leading-4 text-muted-foreground">AI assurance</span>
          </span>
        </Link>
        <Button
          variant="ghost"
          size="icon"
          onClick={onToggle}
          className={cn("hidden h-8 w-8 shrink-0 lg:flex", isCollapsed && "ml-auto")}
          aria-label={isCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!isCollapsed}
        >
          {isCollapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
        </Button>
      </div>

      <nav className="flex-1 space-y-5 overflow-y-auto px-3 py-5" aria-label="Main navigation">
        {navigationGroups.map((group) => (
          <section key={group.name} className="space-y-1">
            <p className={cn("px-3 pb-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-foreground", isCollapsed && "lg:hidden")}>
              {group.name}
            </p>
            {group.items.map((item) => {
              const isActive = pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <Link
                  key={item.name}
                  href={item.href}
                  onClick={onCloseMobile}
                  aria-label={isCollapsed ? item.name : undefined}
                  aria-current={isActive ? "page" : undefined}
                  className={cn(
                    "group relative flex min-h-10 items-center gap-3 rounded-lg px-3 py-2 text-[13px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    isActive
                      ? "bg-accent text-accent-foreground"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground",
                    isCollapsed && "lg:justify-center lg:px-2"
                  )}
                  title={isCollapsed ? item.name : undefined}
                >
                  {isActive && <span className="absolute inset-y-2 left-0 w-0.5 rounded-full bg-primary" aria-hidden="true" />}
                  <item.icon className={cn("h-[18px] w-[18px] shrink-0", isActive ? "text-primary" : "text-muted-foreground group-hover:text-foreground")} aria-hidden="true" />
                  <span className={cn("truncate", isCollapsed && "lg:hidden")}>{item.name}</span>
                </Link>
              );
            })}
          </section>
        ))}
      </nav>

      <div className="shrink-0 border-t border-border/80 p-3">
        {!isCollapsed ? (
          <div className="space-y-2">
            <p className="px-2 text-[10px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
              Quick actions
            </p>
            <Button variant="outline" size="sm" className="w-full justify-start gap-2 bg-background/70" asChild>
              <Link href="/runs/new" onClick={onCloseMobile}>
                <Plus className="h-4 w-4" />
                <span>New Evaluation</span>
              </Link>
            </Button>
            <Button variant="outline" size="sm" className="w-full justify-start gap-2 bg-background/70" asChild>
              <Link href="/suites/new" onClick={onCloseMobile}>
                <Plus className="h-4 w-4" />
                <span>Create Suite</span>
              </Link>
            </Button>
          </div>
        ) : (
          <div className="hidden space-y-2 lg:block">
            <Button variant="outline" size="icon" className="w-full" asChild title="New evaluation" aria-label="New evaluation">
              <Link href="/runs/new" onClick={onCloseMobile}>
                <Plus className="h-4 w-4" />
              </Link>
            </Button>
            <Button variant="outline" size="icon" className="w-full" asChild title="Create suite" aria-label="Create suite">
              <Link href="/suites/new" onClick={onCloseMobile}>
                <FlaskConical className="h-4 w-4" />
              </Link>
            </Button>
          </div>
        )}
        {isCollapsed && (
          <div className="space-y-2 lg:hidden">
            <Button variant="outline" size="sm" className="w-full justify-start gap-2 bg-background/70" asChild>
              <Link href="/runs/new" onClick={onCloseMobile}><Plus className="h-4 w-4" />New Evaluation</Link>
            </Button>
            <Button variant="outline" size="sm" className="w-full justify-start gap-2 bg-background/70" asChild>
              <Link href="/suites/new" onClick={onCloseMobile}><Plus className="h-4 w-4" />Create Suite</Link>
            </Button>
          </div>
        )}
      </div>
    </aside>
  );
};
