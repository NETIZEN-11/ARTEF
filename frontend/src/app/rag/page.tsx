"use client";

import { useState } from "react";
import { AlertTriangle, Database, Loader2, Play } from "lucide-react";

import { DashboardLayout } from "@/components/ui/dashboard-layout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useAuthGuard } from "@/hooks/useAuthGuard";
import { api, handleApiError } from "@/lib/api";

interface MetricSet {
  [name: string]: number;
}

interface RAGEvaluation {
  test_case_id: string;
  overall_score: number;
  execution_time_ms: number;
  errors: string[];
  retrieval_result: {
    metrics: MetricSet;
    errors: string[];
  };
  generation_result: {
    metrics: MetricSet;
    errors: string[];
  };
}

const metricLabels: Record<string, string> = {
  precision: "Retrieval precision",
  recall: "Retrieval recall",
  f1_score: "Retrieval F1",
  mrr: "Mean reciprocal rank",
  ndcg: "NDCG",
  faithfulness: "Faithfulness",
  answer_relevance: "Answer relevance",
  context_recall: "Context recall",
  context_precision: "Context precision",
  factuality: "Factuality",
  hallucination_rate: "Hallucination rate",
};

function MetricList({ metrics }: { metrics: MetricSet }) {
  return (
    <dl className="space-y-4">
      {Object.entries(metrics).map(([name, value]) => {
        const score = Math.max(0, Math.min(1, value));
        return (
          <div key={name}>
            <div className="mb-1 flex justify-between text-sm">
              <dt>{metricLabels[name] ?? name}</dt>
              <dd className="font-medium">{(value * 100).toFixed(1)}%</dd>
            </div>
            <div
              className="h-2 overflow-hidden rounded-full bg-muted"
              role="progressbar"
              aria-label={metricLabels[name] ?? name}
              aria-valuenow={Math.round(score * 100)}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div
                className={`h-full rounded-full ${name === "hallucination_rate" ? "bg-destructive" : "bg-primary"}`}
                style={{ width: `${score * 100}%` }}
              />
            </div>
          </div>
        );
      })}
    </dl>
  );
}

export default function RAGEvaluationPage() {
  const { ready, authenticated } = useAuthGuard();
  const [testCaseId, setTestCaseId] = useState("");
  const [query, setQuery] = useState("");
  const [answer, setAnswer] = useState("");
  const [retrievedDocs, setRetrievedDocs] = useState("[]");
  const [groundTruthDocs, setGroundTruthDocs] = useState("[]");
  const [result, setResult] = useState<RAGEvaluation | null>(null);
  const [evaluating, setEvaluating] = useState(false);
  const [error, setError] = useState("");

  const evaluate = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    setResult(null);

    try {
      const documents: unknown = JSON.parse(retrievedDocs);
      const groundTruth: unknown = JSON.parse(groundTruthDocs);
      if (
        !Array.isArray(documents) ||
        documents.some((document) => !document || typeof document.content !== "string")
      ) {
        throw new Error('Retrieved documents must be a JSON array of objects with a "content" string.');
      }
      if (!Array.isArray(groundTruth) || groundTruth.some((item) => typeof item !== "string")) {
        throw new Error("Ground-truth documents must be a JSON array of strings.");
      }

      setEvaluating(true);
      const response = await api.post("/rag/evaluate", {
        test_case_id: testCaseId.trim() || undefined,
        query,
        answer,
        retrieved_docs: documents,
        ground_truth_docs: groundTruth,
      });
      setResult(response.data);
    } catch (evaluationError) {
      if (evaluationError instanceof SyntaxError) {
        setError("Retrieved documents and ground truth must contain valid JSON.");
      } else if (
        evaluationError instanceof Error &&
        (evaluationError.message.startsWith("Retrieved documents") ||
          evaluationError.message.startsWith("Ground-truth"))
      ) {
        setError(evaluationError.message);
      } else {
        setError(handleApiError(evaluationError));
      }
    } finally {
      setEvaluating(false);
    }
  };

  if (!ready || !authenticated) {
    return (
      <DashboardLayout>
        <div className="flex min-h-[50vh] items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
      </DashboardLayout>
    );
  }

  return (
    <DashboardLayout>
      <div className="mx-auto max-w-7xl space-y-6">
        <header>
          <h1 className="text-3xl font-bold tracking-tight">RAG Evaluation</h1>
          <p className="mt-2 text-muted-foreground">
            Evaluate retrieved context and generated answers against a query and optional ground truth.
          </p>
        </header>

        <div className="flex gap-3 rounded-lg border p-4 text-sm text-muted-foreground">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          Scores are deterministic lexical heuristics over the supplied content, not semantic LLM judgments.
          Retrieval documents are provided by you; this endpoint does not call a retriever or save history.
        </div>

        {error && (
          <div role="alert" className="rounded-lg border border-destructive/50 bg-destructive/5 p-3 text-sm text-destructive">
            {error}
          </div>
        )}

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2"><Database className="h-5 w-5" />Evaluation input</CardTitle>
            <CardDescription>Supply the query, answer, retrieved documents, and optional ground truth.</CardDescription>
          </CardHeader>
          <CardContent>
            <form className="space-y-5" onSubmit={evaluate}>
              <div className="grid gap-4 md:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="rag-case-id">Test case ID (optional)</Label>
                  <Input id="rag-case-id" value={testCaseId} onChange={(event) => setTestCaseId(event.target.value)} />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rag-query">Query</Label>
                  <Input id="rag-query" required minLength={1} value={query} onChange={(event) => setQuery(event.target.value)} />
                </div>
              </div>
              <div className="space-y-2">
                <Label htmlFor="rag-answer">Generated answer</Label>
                <Textarea id="rag-answer" required minLength={1} rows={3} value={answer} onChange={(event) => setAnswer(event.target.value)} />
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="rag-docs">Retrieved documents (JSON array)</Label>
                  <Textarea
                    id="rag-docs"
                    rows={8}
                    className="font-mono text-xs"
                    value={retrievedDocs}
                    onChange={(event) => setRetrievedDocs(event.target.value)}
                    placeholder={'[{"content":"Document text","similarity":0.92}]'}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="rag-ground-truth">Ground-truth documents (JSON string array)</Label>
                  <Textarea
                    id="rag-ground-truth"
                    rows={8}
                    className="font-mono text-xs"
                    value={groundTruthDocs}
                    onChange={(event) => setGroundTruthDocs(event.target.value)}
                    placeholder={'["Expected source text"]'}
                  />
                </div>
              </div>
              <Button type="submit" disabled={evaluating || !query.trim() || !answer.trim()}>
                {evaluating ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
                {evaluating ? "Evaluating..." : "Evaluate RAG"}
              </Button>
            </form>
          </CardContent>
        </Card>

        {result && (
          <section aria-label="RAG evaluation results" className="space-y-4">
            {result.errors.length > 0 && (
              <div role="alert" className="rounded-lg border border-destructive/50 p-3 text-sm text-destructive">
                {result.errors.join("; ")}
              </div>
            )}
            <div className="grid gap-4 sm:grid-cols-3">
              <Card><CardContent className="pt-6"><p className="text-sm text-muted-foreground">Overall score</p><p className="mt-1 text-2xl font-semibold">{(result.overall_score * 100).toFixed(1)}%</p></CardContent></Card>
              <Card><CardContent className="pt-6"><p className="text-sm text-muted-foreground">Execution time</p><p className="mt-1 text-2xl font-semibold">{result.execution_time_ms} ms</p></CardContent></Card>
              <Card><CardContent className="pt-6"><p className="text-sm text-muted-foreground">Test case</p><p className="mt-1 truncate text-2xl font-semibold">{result.test_case_id}</p></CardContent></Card>
            </div>
            <div className="grid gap-4 lg:grid-cols-2">
              <Card>
                <CardHeader><CardTitle>Retrieval quality</CardTitle><CardDescription>Ranking and ground-truth matching metrics.</CardDescription></CardHeader>
                <CardContent><MetricList metrics={result.retrieval_result.metrics} /></CardContent>
              </Card>
              <Card>
                <CardHeader><CardTitle>Answer and context quality</CardTitle><CardDescription>Lexical support, relevance, and hallucination proxies.</CardDescription></CardHeader>
                <CardContent><MetricList metrics={result.generation_result.metrics} /></CardContent>
              </Card>
            </div>
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Badge variant="secondary">Not persisted</Badge>
              This result is shown for the current request only.
            </div>
          </section>
        )}
      </div>
    </DashboardLayout>
  );
}
