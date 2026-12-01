"use client";

import * as React from "react";
import { Sidebar } from "@/components/ui/sidebar";
import { Header } from "@/components/ui/header";
import { cn } from "@/lib/utils";

interface DashboardLayoutProps {
  children: React.ReactNode;
}

export const DashboardLayout: React.FC<DashboardLayoutProps> = ({ children }: DashboardLayoutProps) => {
  const [isSidebarCollapsed, setIsSidebarCollapsed] = React.useState(false);
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = React.useState(false);

  React.useEffect(() => {
    const handleToggle = () => setIsSidebarCollapsed((prev) => !prev);
    const handleOpenMobile = () => setIsMobileSidebarOpen(true);
    const handleCloseMobile = () => setIsMobileSidebarOpen(false);
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setIsMobileSidebarOpen(false);
    };

    document.addEventListener("toggle-sidebar", handleToggle);
    document.addEventListener("open-mobile-sidebar", handleOpenMobile);
    document.addEventListener("close-mobile-sidebar", handleCloseMobile);
    document.addEventListener("keydown", handleKeyDown);

    return () => {
      document.removeEventListener("toggle-sidebar", handleToggle);
      document.removeEventListener("open-mobile-sidebar", handleOpenMobile);
      document.removeEventListener("close-mobile-sidebar", handleCloseMobile);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  return (
    <div className="min-h-dvh bg-background">
      <Sidebar
        isCollapsed={isSidebarCollapsed}
        onToggle={() => setIsSidebarCollapsed((prev) => !prev)}
        isMobileOpen={isMobileSidebarOpen}
        onCloseMobile={() => setIsMobileSidebarOpen(false)}
      />
      <div
        className={cn(
          "min-h-dvh min-w-0 transition-[margin] duration-200",
          isSidebarCollapsed ? "lg:ml-[4.5rem]" : "lg:ml-64"
        )}
      >
        <Header />
        <main
          id="main-content"
          className="dashboard-main min-w-0 overflow-x-hidden px-4 py-6 sm:px-6 lg:px-8"
        >
          <div className="mx-auto w-full max-w-[1680px] min-w-0">{children}</div>
        </main>
      </div>
      <div
        className={cn(
          "fixed inset-0 z-40 bg-black/50 lg:hidden transition-opacity",
          isMobileSidebarOpen ? "opacity-100" : "opacity-0 pointer-events-none"
        )}
        onClick={() => setIsMobileSidebarOpen(false)}
        aria-hidden="true"
      />
    </div>
  );
}
