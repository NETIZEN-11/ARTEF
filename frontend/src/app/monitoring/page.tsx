"use client";

import { useEffect, useState, useCallback } from "react";

import { DashboardLayout } from "@/components/ui/dashboard-layout";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { api, handleApiError } from "@/lib/api";
import { useAuthGuard } from "@/hooks/useAuthGuard";
import { Activity, Shield, AlertTriangle, CheckCircle, Clock } from "lucide-react";

export default function MonitoringPage() {
  const { ready, authenticated } = useAuthGuard();
  const [dashboard, setDashboard] = useState<any>(null);
  const [alerts, setAlerts] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [alertsLoaded, setAlertsLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchData = useCallback(async () => {
    setLoading(true);
    setError(null);
    const errors: string[] = [];

    const [dashboardResult, alertsResult] = await Promise.allSettled([
      api.get("/monitoring/dashboard"),
      api.get("/monitoring/alerts"),
    ]);

    if (dashboardResult.status === "fulfilled" && dashboardResult.value.data) {
      setDashboard(dashboardResult.value.data);
    } else {
      try {
        const fallback = await api.get("/security/security-dashboard");
        setDashboard(fallback.data);
      } catch (fallbackError) {
        setDashboard(null);
        errors.push(
          dashboardResult.status === "rejected"
            ? handleApiError(dashboardResult.reason)
            : handleApiError(fallbackError)
        );
      }
    }

    if (alertsResult.status === "fulfilled") {
      const al = Array.isArray(alertsResult.value.data)
        ? alertsResult.value.data
        : alertsResult.value.data?.alerts || [];
      setAlerts(al);
      setAlertsLoaded(true);
    } else {
      setAlerts([]);
      setAlertsLoaded(false);
      errors.push(handleApiError(alertsResult.reason));
    }

    setError(errors.length ? errors.join(" ") : null);
    setLoading(false);
  }, []);

  useEffect(() => {
    if (!ready || !authenticated) return;
    void fetchData();
  }, [ready, authenticated, fetchData]);

  if (!ready || !authenticated) return <DashboardLayout><div className="flex h-[calc(100vh-4rem)] items-center justify-center"><div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary"></div></div></DashboardLayout>;

  return (
    <DashboardLayout>
      <div className="space-y-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold flex items-center gap-2"><Activity className="h-8 w-8 text-primary" />Monitoring</h1>
            <p className="text-muted-foreground">Continuous AI agent assurance, security events &amp; threat telemetry</p>
          </div>
          <Button onClick={fetchData} variant="outline">Refresh</Button>
        </div>

        <div className="grid gap-4 md:grid-cols-4">
          <Card><CardHeader className="pb-2 flex flex-row items-center justify-between"><CardTitle className="text-sm">Total Alerts</CardTitle><AlertTriangle className="h-4 w-4 text-red-600" /></CardHeader><CardContent><div className="text-2xl font-bold">{loading ? "…" : dashboard?.total_alerts ?? (alertsLoaded ? alerts.length : "—")}</div><p className="text-xs text-muted-foreground">Security events</p></CardContent></Card>
          <Card><CardHeader className="pb-2 flex flex-row items-center justify-between"><CardTitle className="text-sm">Guardrail Hits</CardTitle><Shield className="h-4 w-4 text-blue-600" /></CardHeader><CardContent><div className="text-2xl font-bold">{loading ? "…" : dashboard?.guardrail_stats ? Object.keys(dashboard.guardrail_stats).length : dashboard ? 0 : "—"}</div><p className="text-xs text-muted-foreground">Guardrail events</p></CardContent></Card>
          <Card><CardHeader className="pb-2 flex flex-row items-center justify-between"><CardTitle className="text-sm">Uptime</CardTitle><Clock className="h-4 w-4 text-muted-foreground" /></CardHeader><CardContent><div className="text-2xl font-bold">{loading ? "…" : dashboard?.uptime_seconds !== undefined ? `${Math.floor(dashboard.uptime_seconds / 3600)}h` : dashboard ? "—" : "—"}</div><p className="text-xs text-muted-foreground">Reported uptime</p></CardContent></Card>
          <Card><CardHeader className="pb-2 flex flex-row items-center justify-between"><CardTitle className="text-sm">Status</CardTitle><CheckCircle className={`h-4 w-4 ${dashboard ? "text-green-600" : "text-muted-foreground"}`} /></CardHeader><CardContent><div className={`text-2xl font-bold ${dashboard ? "text-green-600" : "text-muted-foreground"}`}>{loading ? "…" : dashboard?.status ? (dashboard.status.charAt(0).toUpperCase() + dashboard.status.slice(1)) : dashboard ? "Available" : "Unavailable"}</div><p className="text-xs text-muted-foreground">{dashboard ? "Metrics available" : "No dashboard data"}</p></CardContent></Card>
        </div>

        {error && (
          <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 px-4 py-3 text-sm text-destructive">
            {error}
          </div>
        )}

        <div className="grid gap-4 lg:grid-cols-2">
          <Card>
            <CardHeader><CardTitle>Security Dashboard</CardTitle></CardHeader>
            <CardContent>
              {loading ? <p className="text-sm text-muted-foreground">Loading dashboard metrics…</p> : dashboard ? <pre className="bg-muted p-3 rounded text-xs overflow-auto max-h-96">{JSON.stringify(dashboard, null, 2)}</pre> : <div className="text-center py-8 text-muted-foreground"><Activity className="h-12 w-12 mx-auto mb-2 opacity-30" /><p>No dashboard data available</p></div>}
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>Recent Alerts</CardTitle></CardHeader>
            <CardContent>
              {loading ? <p className="text-sm text-muted-foreground">Loading recent alerts…</p> : !alertsLoaded ? <p className="py-8 text-center text-sm text-muted-foreground">Alerts are unavailable.</p> : alerts.length === 0 ? <div className="text-center py-8 text-muted-foreground"><CheckCircle className="h-12 w-12 mx-auto mb-2 opacity-30" /><p>No alerts recorded</p></div> : (
                <div className="space-y-2 max-h-96 overflow-auto">
                  {alerts.map((a: any, i: number) => (
                    <div key={i} className="p-3 border rounded">
                      <div className="flex items-center gap-2"><Badge variant="destructive">{a.severity || a.type}</Badge><span className="text-xs text-muted-foreground">{a.timestamp}</span></div>
                      <p className="text-sm mt-1">{a.guardrail_type || a.type}: {JSON.stringify(a)}</p>
                    </div>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardHeader><CardTitle>Observability Stack</CardTitle></CardHeader>
          <CardContent className="grid md:grid-cols-3 gap-4 text-sm">
            <div className="p-3 border rounded"><p className="font-medium">Prometheus</p><p className="text-muted-foreground">/api/v1/metrics: runs, 24h pass rate, open reviews, regressions and critical findings, run duration, cost. Scraped on :9090 under Docker Compose.</p></div>
            <div className="p-3 border rounded"><p className="font-medium">Grafana</p><p className="text-muted-foreground">:3001 under Docker Compose: &quot;RedTeam Framework Overview&quot;, 8 panels built from those metrics.</p></div>
            <div className="p-3 border rounded"><p className="font-medium">Security events</p><p className="text-muted-foreground">This page: failed logins, rate-limit hits and guardrail matches, kept in memory since the API started.</p></div>
          </CardContent>
        </Card>
      </div>
    </DashboardLayout>
  );
}