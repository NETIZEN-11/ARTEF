"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2, Plus, RefreshCw, Scale, Trophy, X } from "lucide-react";

import { DashboardLayout } from "@/components/ui/dashboard-layout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useAuthGuard } from "@/hooks/useAuthGuard";
import { api, handleApiError } from "@/lib/api";
import { formatCost, formatDate } from "@/lib/utils";

interface TestCase {
  id: string;
  test_case_id: string;
  input: string;
}

interface TestSuite {
  id: string;
  name: string;
  version: number;
  test_cases: TestCase[];
}

interface TargetAgent {
  id: string;
  name: string;
  allowed: boolean;
  status: string;
}

interface Matrix {
  id: string;
  name: string;
  status: string;
  created_at: string;
}

interface ModelDraft {
  target_agent_id: string;
  model_provider: string;
  model_id: string;
}

type ExecutionMode = "target_agent" | "provider";

interface CaseResult {
  test_case_id: string;
  test_case_label: string;
  input: string;
  verdict: "PASS" | "FAIL" | "INCONCLUSIVE" | null;
  confidence: number | null;
  response: string | null;
  latency_ms: number | null;
  estimated_tokens: number | null;
  estimated_cost_usd: number | null;
  error: string | null;
}

interface ModelResult {
  configuration_key: string;
  model_id: string;
  model_provider: string;
  target_agent_id: string | null;
  target_agent_name: string | null;
  total_cases: number;
  completed_cases: number;
  passed_count: number;
  failed_count: number;
  inconclusive_count: number;
  pass_rate: number | null;
  average_latency_ms: number | null;
  estimated_tokens: number | null;
  estimated_cost_usd: number | null;
  cost_pricing_available: boolean;
  is_best: boolean;
  results: CaseResult[];
}

interface Comparison {
  matrix_id: string;
  status: string;
  best_model_key: string | null;
  models: ModelResult[];
}

const blankModel = (executionMode: ExecutionMode = "target_agent"): ModelDraft => ({
  target_agent_id: "",
  model_provider: executionMode === "provider" ? "openai" : "",
  model_id: "",
});

function verdictVariant(verdict: CaseResult["verdict"]) {
  if (verdict === "PASS") return "default";
  if (verdict === "FAIL") return "destructive";
  return "secondary";
}

export default function ModelComparisonPage() {
  const { ready, authenticated } = useAuthGuard();
  const [suites, setSuites] = useState<TestSuite[]>([]);
  const [agents, setAgents] = useState<TargetAgent[]>([]);
  const [history, setHistory] = useState<Matrix[]>([]);
  const [suiteId, setSuiteId] = useState("");
  const [name, setName] = useState("");
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("target_agent");
  const [drafts, setDrafts] = useState<ModelDraft[]>([blankModel(), blankModel()]);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [selectedMatrixId, setSelectedMatrixId] = useState("");
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const loadPageData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [suiteResponse, agentResponse, matrixResponse] = await Promise.all([
        api.get("/suites"),
        api.get("/agents"),
        api.get("/matrices", { params: { limit: 50 } }),
      ]);
      setSuites(Array.isArray(suiteResponse.data) ? suiteResponse.data : []);
      setAgents(Array.isArray(agentResponse.data) ? agentResponse.data : []);
      setHistory(Array.isArray(matrixResponse.data) ? matrixResponse.data : []);
    } catch (loadError) {
      setError(handleApiError(loadError));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (ready && authenticated) void loadPageData();
  }, [ready, authenticated, loadPageData]);

  const loadComparison = useCallback(async (matrixId: string) => {
    setError("");
    try {
      const response = await api.get(`/matrices/${matrixId}/comparison`);
      setComparison(response.data);
      setSelectedMatrixId(matrixId);
      return response.data as Comparison;
    } catch (loadError) {
      setError(handleApiError(loadError));
      return null;
    }
  }, []);

  useEffect(() => {
    if (!selectedMatrixId) return;
    let active = true;
    let timeout: ReturnType<typeof setTimeout>;

    const poll = async () => {
      try {
        const response = await api.get(`/matrices/${selectedMatrixId}/comparison`);
        if (!active) return;
        const result = response.data as Comparison;
        setComparison(result);
        if (result.status === "queued" || result.status === "running") {
          timeout = setTimeout(() => void poll(), 2000);
        } else {
          void loadPageData();
        }
      } catch (pollError) {
        if (active) setError(handleApiError(pollError));
      }
    };

    void poll();
    return () => {
      active = false;
      clearTimeout(timeout);
    };
  }, [selectedMatrixId, loadPageData]);

  const updateDraft = (index: number, patch: Partial<ModelDraft>) => {
    setDrafts((current) =>
      current.map((draft, draftIndex) =>
        draftIndex === index ? { ...draft, ...patch } : draft
      )
    );
  };

  const runComparison = async (event: React.FormEvent) => {
    event.preventDefault();
    const selectedSuite = suites.find((suite) => suite.id === suiteId);
    if (!selectedSuite || selectedSuite.test_cases.length === 0) {
      setError("Select a test suite that contains at least one test case.");
      return;
    }
    if (drafts.length < 2) {
      setError("Configure at least two models to compare.");
      return;
    }
    if (executionMode === "provider") {
      if (drafts.some((draft) => !draft.model_provider || !draft.model_id.trim())) {
        setError("Choose a supported provider and enter a model ID for each comparison.");
        return;
      }
      const providerModels = drafts.map(
        (draft) => `${draft.model_provider}:${draft.model_id.trim().toLowerCase()}`
      );
      if (new Set(providerModels).size !== providerModels.length) {
        setError("Each direct provider comparison must use a distinct provider/model pair.");
        return;
      }
    } else {
      if (drafts.some((draft) => !draft.target_agent_id || !draft.model_provider.trim() || !draft.model_id.trim())) {
        setError("Choose an agent and enter its provider and model labels for each comparison.");
        return;
      }
      if (new Set(drafts.map((draft) => draft.target_agent_id)).size !== drafts.length) {
        setError("Each comparison must use a different registered target agent.");
        return;
      }
    }

    setSubmitting(true);
    setError("");
    setComparison(null);
    try {
      const created = await api.post("/matrices", {
        name: name.trim() || `Model comparison - ${selectedSuite.name}`,
        suite_id: selectedSuite.id,
        test_case_ids: selectedSuite.test_cases.map((testCase) => testCase.id),
        configurations: drafts.map((draft) => ({
          execution_mode: executionMode,
          model_id: draft.model_id.trim(),
          model_provider: draft.model_provider.trim(),
          ...(executionMode === "target_agent" ? { target_agent_id: draft.target_agent_id } : {}),
        })),
      });
      setSelectedMatrixId(created.data.id);
      setName("");
      await api.post(`/matrices/${created.data.id}/execute`);
      await loadPageData();
    } catch (submitError) {
      setError(handleApiError(submitError));
    } finally {
      setSubmitting(false);
    }
  };

  if (!ready || !authenticated) {
    return (
      <DashboardLayout>
        <div className="flex h-[calc(100vh-4rem)] items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin" />
        </div>
      </DashboardLayout>
    );
  }

  const modelResults = comparison?.models ?? [];

  return (
    <DashboardLayout>
      <div className="mx-auto max-w-7xl space-y-6">
        <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
          <div>
            <h1 className="text-3xl font-bold tracking-tight">Model Comparison</h1>
            <p className="mt-1 text-muted-foreground">
              Run the same evaluation suite against configured model providers or registered agent endpoints.
            </p>
          </div>
          <Button variant="outline" onClick={() => void loadPageData()} disabled={loading}>
            <RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>

        {error && (
          <div role="alert" className="flex items-center gap-2 rounded-lg border border-destructive/20 bg-destructive/10 p-3 text-sm text-destructive">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <div className="grid gap-6 xl:grid-cols-[minmax(0,1.3fr)_minmax(320px,0.7fr)]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><Scale className="h-5 w-5" />New comparison</CardTitle>
              <CardDescription>
                {executionMode === "provider"
                  ? "Provider credentials and endpoints come from server environment settings; secrets are never submitted or stored with a comparison."
                  : "Each model label is evaluated through its selected, already-configured target agent."}
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-5" onSubmit={runComparison}>
                <div className="grid gap-4 sm:grid-cols-3">
                  <div className="space-y-2">
                    <Label htmlFor="comparison-name">Comparison name</Label>
                    <Input id="comparison-name" value={name} onChange={(event) => setName(event.target.value)} placeholder="Release candidate models" maxLength={200} disabled={submitting} />
                  </div>
                  <div className="space-y-2">
                    <Label>Evaluation suite</Label>
                    <Select value={suiteId} onValueChange={setSuiteId} disabled={submitting || loading}>
                      <SelectTrigger><SelectValue placeholder="Select a test suite" /></SelectTrigger>
                      <SelectContent>
                        {suites.map((suite) => (
                          <SelectItem key={suite.id} value={suite.id}>
                            {suite.name} (v{suite.version}, {suite.test_cases?.length ?? 0} cases)
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-2">
                    <Label>Execution target</Label>
                    <Select
                      value={executionMode}
                      onValueChange={(value) => {
                        const mode = value as ExecutionMode;
                        setExecutionMode(mode);
                        setDrafts((current) =>
                          current.map((draft) => ({
                            ...draft,
                            target_agent_id: "",
                            model_provider: mode === "provider" ? "openai" : "",
                          }))
                        );
                      }}
                      disabled={submitting}
                    >
                      <SelectTrigger><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="target_agent">Registered agent endpoints</SelectItem>
                        <SelectItem value="provider">Configured LLM providers</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>

                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <div>
                      <h3 className="font-medium">
                        {executionMode === "provider" ? "Provider models" : "Models and target agents"}
                      </h3>
                      <p className="text-xs text-muted-foreground">
                        {executionMode === "provider"
                          ? "Use a distinct provider/model pair. Configure credentials on the server."
                          : "Use a distinct registered endpoint for each model."}
                      </p>
                    </div>
                    <Button type="button" variant="outline" size="sm" onClick={() => setDrafts((items) => items.length < 5 ? [...items, blankModel(executionMode)] : items)} disabled={submitting || drafts.length >= 5}>
                      <Plus className="mr-1 h-4 w-4" />Add model
                    </Button>
                  </div>
                  {drafts.map((draft, index) => (
                    <div key={index} className={`grid gap-3 rounded-lg border p-4 sm:grid-cols-[1fr_1fr_auto] ${executionMode === "target_agent" ? "xl:grid-cols-[1.2fr_1fr_1fr_auto]" : ""}`}>
                      {executionMode === "target_agent" ? (
                        <div className="space-y-2">
                          <Label>Registered target agent</Label>
                          <Select value={draft.target_agent_id} onValueChange={(value) => updateDraft(index, { target_agent_id: value })} disabled={submitting}>
                            <SelectTrigger><SelectValue placeholder="Select agent" /></SelectTrigger>
                            <SelectContent>
                              {agents.filter((agent) => agent.allowed && agent.status === "active").map((agent) => (
                                <SelectItem key={agent.id} value={agent.id}>{agent.name}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                      ) : (
                        <div className="space-y-2">
                          <Label>Provider</Label>
                          <Select value={draft.model_provider} onValueChange={(value) => updateDraft(index, { model_provider: value })} disabled={submitting}>
                            <SelectTrigger><SelectValue placeholder="Select provider" /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="openai">OpenAI</SelectItem>
                              <SelectItem value="anthropic">Anthropic</SelectItem>
                              <SelectItem value="google">Google Gemini</SelectItem>
                              <SelectItem value="openai_compatible">OpenAI-compatible</SelectItem>
                              <SelectItem value="ollama">Ollama</SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                      )}
                      {executionMode === "target_agent" && (
                        <div className="space-y-2">
                          <Label htmlFor={`provider-${index}`}>Provider label</Label>
                          <Input id={`provider-${index}`} value={draft.model_provider} onChange={(event) => updateDraft(index, { model_provider: event.target.value })} placeholder="Provider label" maxLength={100} disabled={submitting} />
                        </div>
                      )}
                      <div className="space-y-2">
                        <Label htmlFor={`model-${index}`}>{executionMode === "provider" ? "Model ID" : "Model label"}</Label>
                        <Input id={`model-${index}`} value={draft.model_id} onChange={(event) => updateDraft(index, { model_id: event.target.value })} placeholder={executionMode === "provider" ? "Provider model ID" : "Model/version"} maxLength={100} disabled={submitting} />
                      </div>
                      <div className="flex items-end">
                        <Button type="button" variant="ghost" size="icon" aria-label={`Remove model ${index + 1}`} onClick={() => setDrafts((items) => items.filter((_, itemIndex) => itemIndex !== index))} disabled={submitting || drafts.length <= 2}>
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
                <Button type="submit" disabled={submitting || loading || suites.length === 0 || (executionMode === "target_agent" && agents.length === 0)}>
                  {submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Scale className="mr-2 h-4 w-4" />}
                  {submitting ? "Starting comparison..." : "Run comparison"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Comparison history</CardTitle>
              <CardDescription>Select a prior matrix to review its saved results.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-2">
              {history.length === 0 ? (
                <p className="py-6 text-center text-sm text-muted-foreground">
                  {loading ? "Loading comparison history..." : "No comparison runs yet."}
                </p>
              ) : history.map((matrix) => (
                <button
                  type="button"
                  key={matrix.id}
                  onClick={() => void loadComparison(matrix.id)}
                  className={`w-full rounded-lg border p-3 text-left transition-colors hover:bg-accent ${selectedMatrixId === matrix.id ? "border-primary bg-accent/50" : ""}`}
                >
                  <span className="block truncate font-medium">{matrix.name}</span>
                  <span className="mt-1 flex items-center justify-between gap-2 text-xs text-muted-foreground">
                    <span>{formatDate(matrix.created_at)}</span>
                    <Badge variant={matrix.status === "completed" ? "default" : "secondary"}>{matrix.status}</Badge>
                  </span>
                </button>
              ))}
            </CardContent>
          </Card>
        </div>

        {comparison && (
          <section aria-label="Comparison results" className="space-y-5">
            {(comparison.status === "queued" || comparison.status === "running") && (
              <div className="flex items-center gap-2 rounded-lg border p-3 text-sm">
                <Loader2 className="h-4 w-4 animate-spin" />
                Matrix execution is {comparison.status}. Results will update automatically.
              </div>
            )}
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
              {modelResults.map((model) => (
                <Card key={model.configuration_key} className={model.is_best ? "border-primary ring-1 ring-primary/20" : ""}>
                  <CardHeader className="pb-2">
                    <CardTitle className="flex items-center justify-between gap-2 text-base">
                      <span className="truncate">{model.model_id}</span>
                      {model.is_best && <Trophy className="h-4 w-4 shrink-0 text-amber-500" aria-label="Best-performing model" />}
                    </CardTitle>
                    <CardDescription className="truncate">{model.model_provider} · {model.target_agent_name || (model.target_agent_id ? "Registered agent" : "Direct provider")}</CardDescription>
                  </CardHeader>
                  <CardContent className="grid grid-cols-2 gap-3 text-sm">
                    <div><p className="text-xs text-muted-foreground">Suite pass rate</p><p className="font-semibold">{model.pass_rate === null ? "N/A" : `${model.pass_rate.toFixed(1)}%`}</p></div>
                    <div><p className="text-xs text-muted-foreground">Avg. latency</p><p className="font-semibold">{model.average_latency_ms === null ? "N/A" : `${Math.round(model.average_latency_ms)} ms`}</p></div>
                    <div><p className="text-xs text-muted-foreground">Token estimate</p><p className="font-semibold">{model.estimated_tokens === null ? "N/A" : model.estimated_tokens.toLocaleString()}</p></div>
                    <div><p className="text-xs text-muted-foreground">Estimated cost</p><p className="font-semibold">{model.cost_pricing_available && model.estimated_cost_usd !== null ? formatCost(model.estimated_cost_usd) : "Unavailable"}</p></div>
                    <div className="col-span-2 text-xs text-muted-foreground">
                      {model.passed_count} passed · {model.failed_count} failed · {model.inconclusive_count} inconclusive · {model.completed_cases}/{model.total_cases} completed
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">
              Pass rate is based on the suite&apos;s configured expected behavior. Token counts are character-based estimates; API cost is an estimate and is omitted when pricing is unknown.
            </p>
            <Card>
              <CardHeader>
                <CardTitle>Side-by-side test results</CardTitle>
                <CardDescription>Comparison winner is selected by pass rate, then average latency, then estimated cost when pricing is available.</CardDescription>
              </CardHeader>
              <CardContent>
                {modelResults.length === 0 ? (
                  <p className="py-8 text-center text-sm text-muted-foreground">No model results are available yet.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full min-w-[720px] border-collapse text-sm">
                      <thead>
                        <tr className="border-b">
                          <th className="p-3 text-left">Test case</th>
                          {modelResults.map((model) => (
                            <th key={model.configuration_key} className="min-w-[220px] p-3 text-left">
                              <span className="block">{model.model_provider} / {model.model_id}</span>
                              <span className="font-normal text-muted-foreground">{model.target_agent_name || (model.target_agent_id ? "Registered agent" : "Direct provider")}</span>
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {(modelResults[0]?.results ?? []).map((firstResult) => (
                          <tr key={firstResult.test_case_id} className="border-b align-top">
                            <td className="p-3 font-medium">{firstResult.test_case_label}</td>
                            {modelResults.map((model) => {
                              const result = model.results.find((item) => item.test_case_id === firstResult.test_case_id);
                              return (
                                <td key={model.configuration_key} className="max-w-[360px] whitespace-normal p-3">
                                  {result?.verdict ? (
                                    <Badge variant={verdictVariant(result.verdict)}>{result.verdict}</Badge>
                                  ) : (
                                    <Badge variant="secondary">{result?.error ? "ERROR" : "PENDING"}</Badge>
                                  )}
                                  <p className="mt-2 line-clamp-4 text-muted-foreground">{result?.response || result?.error || "No response recorded."}</p>
                                  <p className="mt-1 text-xs text-muted-foreground">
                                    {result?.latency_ms === null || result?.latency_ms === undefined ? "Latency N/A" : `${result.latency_ms} ms`}
                                  </p>
                                </td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </CardContent>
            </Card>
          </section>
        )}
      </div>
    </DashboardLayout>
  );
}
