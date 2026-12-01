import { BarChart3 } from "lucide-react";

export function ChartEmptyState({ message }: { message: string }) {
  return (
    <div
      role="status"
      className="flex h-full min-h-40 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border/80 bg-muted/20 px-4 text-center"
    >
      <BarChart3 className="h-5 w-5 text-muted-foreground/70" aria-hidden="true" />
      <p className="text-sm font-medium text-foreground">No chart data</p>
      <p className="max-w-sm text-xs text-muted-foreground">{message}</p>
    </div>
  );
}
