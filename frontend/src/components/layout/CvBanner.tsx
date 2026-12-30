/** App-wide strip on a clean install: nothing is searched or drafted until the user's own CV has been read. */
import { FileText } from "lucide-react";
import { Link } from "react-router";
import { useSystemStatus } from "@/app/queries";

export function CvBanner() {
  const { data } = useSystemStatus();
  if (!data || data.candidate_ready !== false) return null;
  const message = !data.has_master_cv
    ? "Upload your CV to begin. Atlas Apply doesn't search or draft anything until it knows who you are."
    : data.llm_configured
      ? "Claude is reading your CV; job search starts after that. If nothing happens, sign in to Claude Code: claude auth login"
      : "Your CV is saved, but reading it needs Claude Code: install it on this computer and sign in.";
  return (
    <div role="status" className="flex items-center gap-2 border-b border-line bg-accent-soft px-4 py-1.5 text-sm sm:px-6">
      <FileText className="size-4 shrink-0 text-accent-text" />
      <p className="min-w-0 flex-1 text-fg">{message}</p>
      <Link
        to={data.has_master_cv ? "/activity" : "/documents"}
        className="shrink-0 rounded-md bg-surface px-2 py-0.5 text-xs font-medium text-fg shadow-[0_1px_1px_rgba(0,0,0,0.06)] hover:bg-surface-2"
      >
        {data.has_master_cv ? "Agent Activity" : "Upload CV"}
      </Link>
    </div>
  );
}
