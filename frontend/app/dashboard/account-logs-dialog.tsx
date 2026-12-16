import { useEffect, useState } from "react";
import { Spinner, Trash } from "@phosphor-icons/react";
import { Button } from "../../components/ui/button";
import { ModalShell } from "../../components/ui/modal-shell";
import { StatusBadge } from "../../components/ui/status-badge";
import { useLanguage } from "../../context/LanguageContext";
import { type AccountLog, getAccountLogs, clearAccountLogs } from "../../lib/api";

export function AccountLogsDialog({ account, onClose, addToast, formatErrorMessage }: {
  account: string;
  onClose: () => void;
  addToast: (message: string, type: "success" | "error") => void;
  formatErrorMessage: (key: string, error: unknown) => string;
}) {
  const { t } = useLanguage();
  const [accountLogs, setAccountLogs] = useState<AccountLog[]>([]);
  const [logsLoading, setLogsLoading] = useState(true);
  const [loading, setLoading] = useState(false);
  const [showClearLogsDialog, setShowClearLogsDialog] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    getAccountLogs(account, 100, signal)
      .then(logs => { if (!signal.aborted) setAccountLogs(logs); })
      .catch(error => {
        if (!signal.aborted) addToast(formatErrorMessage("logs_fetch_failed", error), "error");
      })
      .finally(() => { if (!signal.aborted) setLogsLoading(false); });
    return () => controller.abort();
  }, [account, revision, addToast, formatErrorMessage]);

  async function handleClearLogs() {
    setLoading(true);
    try {
      await clearAccountLogs(account);
      addToast(t("clear_logs_success"), "success");
      setShowClearLogsDialog(false);
      setAccountLogs([]);
      setLogsLoading(true);
      setRevision(value => value + 1);
    } catch (error) {
      addToast(formatErrorMessage("clear_logs_failed", error), "error");
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <ModalShell
        open
        title={`${account} ${t("running_logs")}`}
        onClose={onClose}
        className="max-w-[52rem]"
        contentClassName="max-h-[78vh] overflow-y-auto bg-[var(--bg-secondary)] p-4 font-mono text-[12px] leading-6 custom-scrollbar md:p-5"
        footer={
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="rounded-full border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-3 py-1 text-[11px] font-medium text-[var(--text-secondary)]">
              {t("logs_summary")
                .replace("{count}", accountLogs.length.toString())
                .replace("{days}", "3")}
            </div>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
              {accountLogs.length > 0 && (
                <Button variant="destructive" size="sm" onClick={() => setShowClearLogsDialog(true)} disabled={loading}>
                  <Trash weight="bold" size={14} />
                  {t("clear_logs")}
                </Button>
              )}
              <Button variant="secondary" size="sm" onClick={onClose}>
                {t("close")}
              </Button>
            </div>
          </div>
        }
      >
        {logsLoading ? (
          <div className="flex min-h-[220px] flex-col items-center justify-center gap-3 rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-6 text-center text-[var(--text-tertiary)]">
            <Spinner className="animate-spin" size={16} />
            <div className="text-sm font-medium text-[var(--text-primary)]">{t("loading")}</div>
          </div>
        ) : accountLogs.length === 0 ? (
          <div className="flex min-h-[220px] items-center justify-center rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-6 text-center text-sm text-[var(--text-tertiary)]">
            {t("no_logs")}
          </div>
        ) : (
          <div className="space-y-4">
            {accountLogs.map((log, i) => (
              <div key={i} className="overflow-hidden rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-secondary)] shadow-sm">
                <div className="flex flex-col gap-3 border-b border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="space-y-2">
                    <div className="text-[11px] font-medium uppercase tracking-[0.12em] text-[var(--text-tertiary)]">
                      {new Date(log.created_at).toLocaleString()}
                    </div>
                    <div className="text-sm font-semibold text-[var(--text-primary)]">
                      {`${t("task_label")}：${log.task_name}${log.success ? t("task_exec_success") : t("task_exec_failed")}`}
                    </div>
                  </div>
                  <StatusBadge tone={log.success ? "success" : "danger"}>
                    {log.success ? t("success") : t("failure")}
                  </StatusBadge>
                </div>
                <div className="space-y-3 p-4 md:p-5">
                  {log.bot_message ? (
                    <div className="rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-3 py-2.5 text-[var(--text-secondary)] whitespace-pre-wrap break-words leading-relaxed md:max-w-[46rem]">
                      <span className="text-[var(--text-tertiary)]">{t("bot_reply")}：</span>
                      {log.bot_message}
                    </div>
                  ) : null}
                  {log.message && !["Success", "Failed", "执行成功", "执行失败"].includes(log.message.trim()) ? (
                    <pre className="rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-primary)] px-3 py-3 whitespace-pre-wrap break-words leading-relaxed text-[var(--text-secondary)] overflow-x-auto md:max-w-[46rem]">
                      {log.message}
                    </pre>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        )}
      </ModalShell>
      <ModalShell
        open={showClearLogsDialog}
        title={t("clear_logs")}
        description={t("clear_logs_confirm").replace("{name}", account)}
        onClose={() => {
          if (!loading) {
            setShowClearLogsDialog(false);
          }
        }}
        className="max-w-md"
        footer={
          <div className="flex gap-3">
            <Button variant="secondary" className="flex-1" onClick={() => setShowClearLogsDialog(false)} disabled={loading}>
              {t("cancel")}
            </Button>
            <Button variant="destructive" className="flex-1" onClick={handleClearLogs} disabled={loading}>
              {loading ? <Spinner className="animate-spin" /> : t("clear_logs")}
            </Button>
          </div>
        }
      >
        <div className="text-sm text-[var(--text-secondary)]">{account}</div>
      </ModalShell>
    </>
  );
}
