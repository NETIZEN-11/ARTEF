"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Sun, Moon, Monitor, LogOut, User, Settings, Menu, ChevronRight } from "lucide-react";
import { useTheme } from "next-themes";

const routeLabels: Record<string, string> = {
  "/dashboard": "Dashboard",
  "/analytics": "Analytics",
  "/baselines": "Baselines",
  "/code-scan": "Code Scanning",
  "/compare": "Model Comparison",
  "/guardrails": "Guardrails",
  "/mcp": "MCP Proxy",
  "/monitoring": "Monitoring",
  "/rag": "RAG Evaluation",
  "/redteam": "Red Teaming",
  "/reports": "Reports",
  "/security": "Model Security",
  "/settings": "Settings",
  "/agents": "Target Agents",
  "/runs": "Evaluation Runs",
  "/suites": "Test Suites",
  "/reviews": "Review Queue",
};

function getBreadcrumb(pathname: string) {
  const sections = [
    { prefix: "/runs", section: "Evaluation" },
    { prefix: "/suites", section: "Evaluation" },
    { prefix: "/agents", section: "Evaluation" },
    { prefix: "/compare", section: "Evaluation" },
    { prefix: "/rag", section: "Evaluation" },
    { prefix: "/redteam", section: "Security" },
    { prefix: "/guardrails", section: "Security" },
    { prefix: "/security", section: "Security" },
    { prefix: "/code-scan", section: "Security" },
    { prefix: "/mcp", section: "Security" },
    { prefix: "/monitoring", section: "Operations" },
    { prefix: "/baselines", section: "Operations" },
    { prefix: "/reviews", section: "Operations" },
    { prefix: "/reports", section: "Operations" },
    { prefix: "/analytics", section: "Operations" },
    { prefix: "/settings", section: "Administration" },
  ];
  const route = sections.find(({ prefix }) => pathname.startsWith(prefix));
  const page =
    routeLabels[pathname] ??
    (pathname === "/runs/new" ? "New evaluation" :
      pathname.startsWith("/runs/") ? "Run details" :
        pathname === "/suites/new" ? "Create test suite" :
          pathname.startsWith("/suites/") ? "Suite details" :
            pathname.startsWith("/agents/") ? "Agent details" :
              pathname.startsWith("/reviews/") ? "Review details" : "Dashboard");
  return { section: route?.section ?? "Workspace", page };
}

export const Header: React.FC = () => {
  const [mounted, setMounted] = React.useState(false);
  const { user, isAuthenticated, logout } = useAuth();
  const { setTheme } = useTheme();
  const router = useRouter();
  const pathname = usePathname();
  const breadcrumb = getBreadcrumb(pathname);

  React.useEffect(() => {
    setMounted(true);
  }, []);

  /**
   * Log out and leave the protected area.
   *
   * Clearing the token alone left the user on a dashboard whose every
   * request returned 401, so the navigation is part of the operation.
   */
  const handleLogout = () => {
    logout();
    router.replace("/login");
  };

  return (
    <header className="sticky top-0 z-30 h-14 border-b border-border/80 bg-background/90 backdrop-blur supports-[backdrop-filter]:bg-background/75 sm:h-16">
      <a href="#main-content" className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-2 focus:z-[60] focus:rounded-md focus:bg-card focus:px-3 focus:py-2 focus:text-sm focus:shadow-lg">
        Skip to content
      </a>
      <div className="flex h-full min-w-0 items-center justify-between gap-3 px-3 sm:px-5 lg:px-7">
        <div className="flex items-center gap-4">
          <Button
            variant="ghost"
            size="icon"
            className="h-9 w-9 shrink-0 lg:hidden"
            onClick={() => document.dispatchEvent(new CustomEvent("open-mobile-sidebar"))}
            aria-label="Open navigation menu"
          >
            <Menu className="h-5 w-5" />
          </Button>
          <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-2 text-sm">
            <span className="hidden text-muted-foreground sm:inline">{breadcrumb.section}</span>
            <ChevronRight className="hidden h-3.5 w-3.5 text-muted-foreground sm:block" aria-hidden="true" />
            <span className="truncate font-semibold text-foreground" aria-current="page">{breadcrumb.page}</span>
          </nav>
        </div>

        <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-2">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon" className="relative h-9 w-9 rounded-full" aria-label="Appearance settings">
                <Sun className="h-5 w-5 rotate-0 scale-100 transition-all dark:-rotate-90 dark:scale-0" />
                <Moon className="absolute h-5 w-5 rotate-90 scale-0 transition-all dark:rotate-0 dark:scale-100" />
                <span className="sr-only">Toggle theme</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              <DropdownMenuLabel>Appearance</DropdownMenuLabel>
              <DropdownMenuItem onClick={() => setTheme("light")}>
                <Sun className="mr-2 h-4 w-4" />
                <span>Light</span>
              </DropdownMenuItem>
              <DropdownMenuItem onClick={() => setTheme("dark")}>
                <Moon className="mr-2 h-4 w-4" />
                <span>Dark</span>
              </DropdownMenuItem>
              <DropdownMenuItem onClick={() => setTheme("system")}>
                <Monitor className="mr-2 h-4 w-4" />
                <span>System</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>

          {mounted && isAuthenticated && user && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  className="relative h-9 w-9 rounded-full p-0"
                  aria-label={`Account: ${user.username}`}
                >
                  <Avatar className="h-9 w-9">
                    {/* The avatar is rendered locally from the username. Sending
                        the user's email address to a third-party avatar service
                        would leak PII to an external host. */}
                    <AvatarFallback>{user.username.charAt(0).toUpperCase()}</AvatarFallback>
                  </Avatar>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-56">
                <DropdownMenuLabel className="font-normal">
                  <div className="flex flex-col space-y-1">
                    <p className="text-sm font-medium leading-none">{user.username}</p>
                    <p className="text-xs leading-none text-muted-foreground">{user.email}</p>
                  </div>
                </DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <Link href="/settings"><User className="mr-2 h-4 w-4" />Profile</Link>
                </DropdownMenuItem>
                <DropdownMenuItem asChild>
                  <Link href="/settings"><Settings className="mr-2 h-4 w-4" />Settings</Link>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-destructive focus:text-destructive-foreground" onClick={handleLogout}>
                  <LogOut className="mr-2 h-4 w-4" />
                  Log out
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      </div>
    </header>
  );
}