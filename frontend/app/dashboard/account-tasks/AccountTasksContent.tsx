"use client";

import { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { ensureAccessToken, logout } from "../../../lib/auth";
import { listSignTasks, deleteSignTask, runSignTask, getSignTaskHistory, getSignTaskHistoryState, createSignTask, updateSignTask, setSignTaskEnabled, exportSignTask, importSignTask, getSchedulerStatus, SignTask, SignTaskChat, SignTaskHistoryItem, CreateSignTaskRequest, SchedulerStatus } from "../../../lib/api";
import { Plus, Spinner, ArrowClockwise, ListDashes, Copy, ClipboardText, Lightning, CaretLeft, Gear, SignOut } from "@phosphor-icons/react";
import { ToastContainer, useToast } from "../../../components/ui/toast";
import { PageLoading } from "../../../components/ui/page-loading";
import { EmptyState } from "../../../components/ui/empty-state";
import { IconButton } from "../../../components/ui/icon-button";
import { ModalShell } from "../../../components/ui/modal-shell";
import { FormField } from "../../../components/ui/form-field";
import { Input } from "../../../components/ui/input";
import { Button } from "../../../components/ui/button";
import { StatusBadge } from "../../../components/ui/status-badge";
import { ThemeLanguageToggle } from "../../../components/ThemeLanguageToggle";
import { AppFooter } from "../../../components/app-footer";
import { cn } from "../../../lib/utils";
import { useLanguage } from "../../../context/LanguageContext";

import { HistoryLogView, formatFlowDateTime, runSummaryStatusLabel, runSummaryTone, compactRunSummaryParts, getHistoryDiagnostics, formatHistoryForAi, formatHistoryRawJson, HistoryFlowGroups } from "./task-history";

import { TaskActionEditor } from "./task-action-editor";
import { WAIT_MIN, WAIT_MAX } from "../../../lib/api/generated";
import { TaskItem } from "./task-item";
import { ChatPicker } from "./chat-picker";

import { isValidWaitSeconds, TaskFormAction, isSuccessAssertionAction, TaskFormState, toSuccessKeywords, initialTaskForm } from "./task-form";

import { TaskAdvancedSettings } from "./task-advanced-settings";
import { chatToForm, formToChat, replaceEditedChat, findInvalidChatIndex } from "./task-form";

import { getNewRunResult } from "./task-history";

import { useTaskMonitor } from "./use-task-monitor";

type TaskFilterKey = "all" | "enabled" | "disabled" | "success" | "failed" | "pending" | "unregistered";

export default function AccountTasksContent() {
    const searchParams = useSearchParams();
    const accountName = searchParams.get("name") || "";
    // Only the open/closed state survives an account switch. Drafts, task
    // selection, requests and mutation callbacks belong to a single account.
    const [showCreateDialog, setShowCreateDialog] = useState(false);
    return <AccountTasks key={accountName} accountName={accountName}
        shouldOpenCreate={searchParams.get("new") === "1"}
        showCreateDialog={showCreateDialog} setShowCreateDialog={setShowCreateDialog} />;
}

function historyKey(log: SignTaskHistoryItem, index: number) {
    return log.id ?? `${log.time}-${index}`;
}

function AccountTasks({ accountName, shouldOpenCreate, showCreateDialog, setShowCreateDialog }: {
    accountName: string;
    shouldOpenCreate: boolean;
    showCreateDialog: boolean;
    setShowCreateDialog: (open: boolean) => void;
}) {
    const router = useRouter();
    const { t, language } = useLanguage();
    const active = useRef(true);
    const { toasts, addToast, removeToast } = useToast();
    const fieldLabelClass = "text-xs font-bold uppercase tracking-wider text-[var(--text-tertiary)] mb-1 block";
    const selectClassName = "flex h-10 w-full rounded-[12px] border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-4 py-2 text-sm text-[var(--text-primary)] transition-all duration-150 focus-visible:outline-none focus-visible:border-[var(--accent)] focus-visible:ring-2 focus-visible:ring-[var(--accent-muted)] disabled:cursor-not-allowed disabled:opacity-50";
    const textareaClassName = "w-full rounded-[12px] border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-4 py-3 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] transition-all duration-150 focus-visible:outline-none focus-visible:border-[var(--accent)] focus-visible:ring-2 focus-visible:ring-[var(--accent-muted)] disabled:cursor-not-allowed disabled:opacity-50";

    const [token, setLocalToken] = useState<string | null>(null);
    const [tasks, setTasks] = useState<SignTask[]>([]);
    const [schedulerStatus, setSchedulerStatus] = useState<SchedulerStatus | null>(null);
    const [loading, setLoading] = useState(false);
    const [runningTaskName, setRunningTaskName] = useState<string | null>(null);
    const runHistoryBaseline = useRef<{ account: string; task: string; time: string | null | undefined } | null>(null);
    const [liveMonitorTaskName, setLiveMonitorTaskName] = useState<string | null>(null);
    const [refreshingChats, setRefreshingChats] = useState(false);
    const [historyTaskName, setHistoryTaskName] = useState<string | null>(null);
    const [historyLogs, setHistoryLogs] = useState<SignTaskHistoryItem[]>([]);
    const [selectedHistoryKey, setSelectedHistoryKey] = useState<string | number | null>(null);
    const [historyLogView, setHistoryLogView] = useState<HistoryLogView>("read");
    const [historyFailureOnly, setHistoryFailureOnly] = useState(false);
    const [historyExpandDetails, setHistoryExpandDetails] = useState(false);
    const [historyLoading, setHistoryLoading] = useState(false);
    const dialogActionsDisabled = loading || refreshingChats;

    const addToastRef = useRef(addToast);
    const tRef = useRef(t);
    const loadController = useRef<AbortController | null>(null);
    useEffect(() => {
        addToastRef.current = addToast;
        tRef.current = t;
    }, [addToast, t]);

    const formatErrorMessage = useCallback((key: string, err?: any) => {
        const base = tRef.current ? tRef.current(key) : key;
        const code = err?.code;
        return code ? `${base} (${code})` : base;
    }, []);
    const handleAccountSessionInvalid = useCallback((err: any) => {
        if (err?.code !== "ACCOUNT_SESSION_INVALID") return false;
        const toast = addToastRef.current;
        const message = tRef.current
            ? tRef.current("account_session_invalid")
            : "Account session expired, please login again";
        if (toast) {
            toast(message, "error");
        }
        setTimeout(() => {
            router.replace("/dashboard");
        }, 800);
        return true;
    }, [router]);

    const [newTask, setNewTask] = useState<TaskFormState>(() => initialTaskForm("range"));

    const [showEditDialog, setShowEditDialog] = useState(false);
    const [editingChats, setEditingChats] = useState<SignTaskChat[]>([]);
    const [editingChatIndex, setEditingChatIndex] = useState(0);
    const [editingRandomSeconds, setEditingRandomSeconds] = useState(0);
    const [editingTaskName, setEditingTaskName] = useState("");
    const [editTask, setEditTask] = useState<TaskFormState>(() => initialTaskForm("fixed"));
    const [copyTaskDialog, setCopyTaskDialog] = useState<{ taskName: string; config: string } | null>(null);
    const [showPasteDialog, setShowPasteDialog] = useState(false);
    const [pasteTaskConfigInput, setPasteTaskConfigInput] = useState("");
    const [copyingConfig, setCopyingConfig] = useState(false);
    const [importingPastedConfig, setImportingPastedConfig] = useState(false);
    const [deleteTaskName, setDeleteTaskName] = useState<string | null>(null);
    const [taskFilter, setTaskFilter] = useState<TaskFilterKey>("all");

    const [checking, setChecking] = useState(true);
    const isZh = language === "zh";
    const taskNamePlaceholder = isZh ? "\u7559\u7A7A\u4F7F\u7528\u9ED8\u8BA4\u540D\u79F0" : "Leave empty to use default name";
    const pasteTaskTitle = isZh ? "\u7C98\u8D34\u5BFC\u5165\u4EFB\u52A1" : "Paste Task";
    const copyTaskDialogTitle = isZh ? "\u590D\u5236\u4EFB\u52A1\u914D\u7F6E" : "Copy Task Config";
    const copyTaskDialogDesc = isZh ? "\u4EE5\u4E0B\u662F\u4EFB\u52A1\u914D\u7F6E\uFF0C\u53EF\u624B\u52A8\u590D\u5236\u6216\u70B9\u51FB\u4E00\u952E\u590D\u5236\u3002" : "Task config is ready. Copy manually or use one-click copy.";
    const copyConfigAction = isZh ? "\u4E00\u952E\u590D\u5236" : "Copy";
    const filteredEmptyTitle = isZh ? "没有符合当前筛选的任务" : "No tasks match this filter";
    const filteredEmptyDesc = isZh ? "试试切换其它状态，或切回全部后查看全部任务。" : "Try another status, or switch back to all tasks.";
    const taskFilterOptions: Array<{ value: TaskFilterKey; label: string }> = [
        { value: "all", label: isZh ? "全部" : "All" },
        { value: "enabled", label: isZh ? "自动调度" : "Auto" },
        { value: "disabled", label: isZh ? "已暂停" : "Paused" },
        { value: "success", label: isZh ? "今日已完成" : "Completed today" },
        { value: "failed", label: isZh ? "最近失败" : "Recent failure" },
        { value: "pending", label: isZh ? "待完成" : "Pending" },
        { value: "unregistered", label: isZh ? "调度缺失" : "Missing schedule" },
    ];
    const pasteTaskDialogTitle = isZh ? "\u7C98\u8D34\u5BFC\u5165\u4EFB\u52A1" : "Paste Task Config";
    const pasteTaskDialogDesc = isZh ? "\u65E0\u6CD5\u76F4\u63A5\u8BFB\u53D6\u526A\u8D34\u677F\uFF0C\u8BF7\u5728\u4E0B\u65B9\u7C98\u8D34\u914D\u7F6E\u540E\u5BFC\u5165\u3002" : "Clipboard read failed. Paste config below and import.";
    const pasteTaskDialogPlaceholder = isZh ? "\u5728\u6B64\u7C98\u8D34\u4EFB\u52A1\u914D\u7F6E JSON..." : "Paste task config JSON here...";
    const importTaskAction = isZh ? "\u5BFC\u5165\u4EFB\u52A1" : "Import Task";
    const clipboardReadFailed = isZh ? "\u65E0\u6CD5\u8BFB\u53D6\u526A\u8D34\u677F\uFF0C\u5DF2\u5207\u6362\u4E3A\u624B\u52A8\u7C98\u8D34\u5BFC\u5165" : "Clipboard read failed, switched to manual paste import";
    const copyTaskSuccess = (taskName: string) =>
        isZh ? `\u4EFB\u52A1 ${taskName} \u5DF2\u590D\u5236\u5230\u526A\u8D34\u677F` : `Task ${taskName} copied to clipboard`;
    const copyTaskFailed = isZh ? "\u590D\u5236\u4EFB\u52A1\u5931\u8D25" : "Copy task failed";
    const pasteTaskSuccess = (taskName: string) =>
        isZh ? `\u4EFB\u52A1 ${taskName} \u5BFC\u5165\u6210\u529F` : `Task ${taskName} imported`;
    const pasteTaskFailed = isZh ? "\u7C98\u8D34\u4EFB\u52A1\u5931\u8D25" : "Paste task failed";
    const clipboardUnsupported = isZh ? "\u5F53\u524D\u73AF\u5883\u4E0D\u652F\u6301\u526A\u8D34\u677F\u64CD\u4F5C" : "Clipboard API is not available";
    const copyTaskFallbackManual = isZh ? "\u81EA\u52A8\u590D\u5236\u5931\u8D25\uFF0C\u8BF7\u5728\u5F39\u7A97\u5185\u624B\u52A8\u590D\u5236" : "Auto copy failed, please copy manually from dialog";

    const sanitizeTaskName = useCallback((raw: string) => {
        return raw
            .trim()
            .replace(/[<>:"/\\|?*]+/g, "_")
            .replace(/\s+/g, "_")
            .replace(/_+/g, "_")
            .replace(/^_+|_+$/g, "")
            .slice(0, 64);
    }, []);

    const isActionValid = useCallback((action: TaskFormAction) => {
        const actionId = Number(action?.action);
        if (action.action === 10) return isValidWaitSeconds(action.seconds);
        if (actionId === 1 || actionId === 3) {
            return Boolean(("text" in action ? action.text : "").trim());
        }
        if (actionId === 2) {
            return Boolean(("dice" in action ? action.dice : "").trim());
        }
        if (isSuccessAssertionAction(action)) {
            return toSuccessKeywords(action.raw_input).length > 0;
        }
        return [4, 5, 6, 7, 8].includes(actionId);
    }, []);

    const validateActions = (actions: TaskFormAction[]) => {
        if (actions.length && actions.every(isActionValid)) return true;
        const invalidWait = actions.some(action => action.action === 10 && !isValidWaitSeconds(action.seconds));
        const waitError = isZh
            ? `等待秒数必须为 ${WAIT_MIN}–${WAIT_MAX} 的整数`
            : `Wait seconds must be an integer from ${WAIT_MIN} to ${WAIT_MAX}`;
        addToast(invalidWait ? waitError : t("add_action_error"), "error");
        return false;
    };

    const loadData = useCallback(async () => {
        if (!active.current) return;
        loadController.current?.abort();
        const controller = new AbortController();
        loadController.current = controller;
        const { signal } = controller;
        try {
            setLoading(true);
            const [tasksData, schedulerData] = await Promise.all([
                listSignTasks(accountName, false, signal),
                getSchedulerStatus(accountName, signal),
            ]);
            if (signal.aborted) return;
            setTasks(tasksData);
            setSchedulerStatus(schedulerData);
        } catch (err: any) {
            if (signal.aborted || handleAccountSessionInvalid(err)) return;
            const toast = addToastRef.current;
            if (toast) {
                toast(formatErrorMessage("load_failed", err), "error");
            }
            return;
        } finally {
            if (!signal.aborted) setLoading(false);
        }
    }, [accountName, formatErrorMessage, handleAccountSessionInvalid]);

    useEffect(() => {
        let mounted = true;
        active.current = true;

        void (async () => {
            const tokenStr = await ensureAccessToken();
            if (!mounted) return;
            if (!tokenStr) {
                router.replace("/");
                return;
            }
            if (!accountName) {
                router.replace("/dashboard");
                return;
            }
            if (shouldOpenCreate) {
                setShowEditDialog(false);
                setShowCreateDialog(true);
                router.replace(`/dashboard/account-tasks?name=${encodeURIComponent(accountName)}`);
                return;
            }
            setLocalToken(tokenStr);
            setChecking(false);
            loadData();
        })();

        return () => {
            mounted = false;
            active.current = false;
            loadController.current?.abort();
        };
    }, [accountName, loadData, router, shouldOpenCreate, setShowCreateDialog]);

    useEffect(() => {
        if (loading || !schedulerStatus || !(schedulerStatus.sync_failures || schedulerStatus.pending_history)) return;
        let stopped = false;
        let controller: AbortController | undefined;
        let timer: ReturnType<typeof setTimeout>;
        const poll = async () => {
            if (!document.hidden) {
                const current = new AbortController();
                controller = current;
                const deadline = setTimeout(() => current.abort(), 10000);
                try {
                    const next = await getSchedulerStatus(accountName, current.signal);
                    if (next.sync_failures !== schedulerStatus.sync_failures ||
                        next.pending_history !== schedulerStatus.pending_history) {
                        // A repaired config may have been omitted from the original task list.
                        const refreshed = await listSignTasks(accountName, false, current.signal);
                        if (!current.signal.aborted) {
                            setTasks(refreshed);
                            setSchedulerStatus(next);
                            return;
                        }
                    }
                } catch (err) {
                    if (stopped || handleAccountSessionInvalid(err)) return;
                } finally {
                    clearTimeout(deadline);
                }
            }
            if (!stopped) timer = setTimeout(poll, 5000);
        };
        timer = setTimeout(poll, 5000);
        return () => {
            stopped = true;
            clearTimeout(timer);
            controller?.abort();
        };
    }, [accountName, loading, schedulerStatus, handleAccountSessionInvalid]);

    useEffect(() => {
        if (!token || !historyTaskName) return;
        let stopped = false;
        let inFlight = false;
        let resumeRequested = false;
        let revision: string | null = null;
        let controller: AbortController | undefined;
        let timer: ReturnType<typeof setTimeout>;
        const refresh = async () => {
            if (stopped || document.hidden || inFlight) return;
            inFlight = true;
            resumeRequested = false;
            controller = new AbortController();
            const current = controller;
            const deadline = setTimeout(() => current.abort(), 10000);
            let delay = 15000;
            try {
                const state = await getSignTaskHistoryState(historyTaskName, accountName, current.signal);
                if (stopped || current.signal.aborted) return;
                delay = state.running ? 5000 : 15000;
                if (revision !== state.revision) {
                    const logs = await getSignTaskHistory(historyTaskName, accountName, 30, current.signal);
                    if (stopped || current.signal.aborted) return;
                    setHistoryLogs(logs);
                    revision = state.revision;
                }
            } catch (err: any) {
                if (!stopped && !current.signal.aborted && revision === null) {
                    addToastRef.current?.(formatErrorMessage("logs_fetch_failed", err), "error");
                }
            } finally {
                clearTimeout(deadline);
                inFlight = false;
                if (!stopped) {
                    setHistoryLoading(false);
                    if (!document.hidden) timer = setTimeout(refresh, resumeRequested ? 0 : delay);
                }
            }
        };
        const onVisibility = () => {
            clearTimeout(timer);
            if (document.hidden) controller?.abort();
            else { resumeRequested = true; void refresh(); }
        };
        document.addEventListener("visibilitychange", onVisibility);
        void refresh();
        return () => {
            stopped = true;
            controller?.abort();
            clearTimeout(timer);
            document.removeEventListener("visibilitychange", onVisibility);
        };
    }, [token, historyTaskName, accountName, liveMonitorTaskName, formatErrorMessage]);

    const monitorUnavailable = useTaskMonitor(accountName, liveMonitorTaskName, async (historyPending) => {
        const taskName = liveMonitorTaskName;
        const baseline = runHistoryBaseline.current;
        setRunningTaskName(null);
        setLiveMonitorTaskName(null);
        if (historyPending) {
            await loadData();
            return;
        }
        try {
            const logs = await getSignTaskHistory(taskName!, accountName, 1, AbortSignal.timeout(10000));
            const latest = baseline?.account === accountName && baseline.task === taskName
                ? getNewRunResult(logs, baseline.time) : undefined;
            addToast(latest
                ? (latest.success ? (isZh ? `任务 ${taskName} 执行成功` : `Task ${taskName} succeeded`) : (isZh ? `任务 ${taskName} 执行失败` : `Task ${taskName} failed`))
                : (isZh ? "任务已结束，暂无执行结果" : "Task finished; result unavailable"),
                latest ? (latest.success ? "success" : "error") : "info");
        } catch {
            addToast(isZh ? "任务已结束，但结果暂时无法读取，请稍后查看历史" : "Task finished, but its result is unavailable. Check history later.", "info");
        }
        await loadData();
    });

    const applyChatSelection = (chatId: number, chatName: string) => {
        if (showCreateDialog) {
            setNewTask({
                ...newTask,
                name: newTask.name || chatName,
                chat_id: chatId,
                chat_id_manual: chatId !== 0 ? chatId.toString() : "",
                chat_name: chatName,
            });
        } else {
            setEditTask({
                ...editTask,
                chat_id: chatId,
                chat_id_manual: chatId !== 0 ? chatId.toString() : "",
                chat_name: chatName,
            });
        }
    };

    const handleDeleteTask = async (taskName: string) => {
        if (!token) return;

        try {
            setLoading(true);
            await deleteSignTask(taskName, accountName);
            setDeleteTaskName(null);
            await loadData();
        } catch (err: any) {
            if (err.status !== 404 && !err.message?.includes("not exist")) {
                addToast(formatErrorMessage("delete_failed", err), "error");
            } else {
                setDeleteTaskName(null);
                await loadData();
            }
        } finally {
            setLoading(false);
        }
    };

    const handleRunTask = async (taskName: string) => {
        if (!token || loading || refreshingChats) return;

        try {
            setRunningTaskName(taskName);
            const baseline = { account: accountName, task: taskName, time: undefined as string | null | undefined };
            try {
                const history = await getSignTaskHistory(taskName, accountName, 1, AbortSignal.timeout(10000));
                baseline.time = history[0]?.time ?? null;
            } catch { /* A missing baseline must never be treated as a confirmed result. */ }
            if (!active.current) return;
            runHistoryBaseline.current = baseline;
            const result = await runSignTask(taskName, accountName);

            if (result.started) {
                setLiveMonitorTaskName(taskName);
                addToast(
                    isZh ? `任务 ${taskName} 已开始执行` : `Task ${taskName} started`,
                    "info"
                );
            } else if (result.code === "TASK_ALREADY_RUNNING") {
                setLiveMonitorTaskName(taskName);
                addToast(language === "zh" ? "该任务正在运行中，已在后台监控完成状态" : "Task is already running. Monitoring completion in background.", "info");
            } else if (result.code === "TASK_HISTORY_PENDING") {
                setRunningTaskName(null);
                setLiveMonitorTaskName(null);
                await loadData();
            } else {
                addToast(result.error || t("task_run_failed"), "error");
                setRunningTaskName(null);
                setLiveMonitorTaskName(null);
            }
        } catch (err: any) {
            setRunningTaskName(null);
            setLiveMonitorTaskName(null);
            addToast(formatErrorMessage("task_run_failed", err), "error");
        }
    };

    const handleToggleTaskEnabled = async (task: SignTask) => {
        if (!token) return;

        const nextEnabled = !task.enabled;
        try {
            setLoading(true);
            await setSignTaskEnabled(task.name, accountName, nextEnabled);
            await loadData();
            addToast(
                nextEnabled
                    ? (isZh ? "已恢复自动执行" : "Auto scheduling resumed")
                    : (isZh ? "已暂停自动执行，仍可手动运行" : "Auto scheduling paused; manual run remains available"),
                "success"
            );
        } catch (err: any) {
            addToast(
                nextEnabled
                    ? (isZh ? `恢复自动执行失败: ${err?.message || ""}` : `Failed to resume auto scheduling: ${err?.message || ""}`)
                    : (isZh ? `暂停自动执行失败: ${err?.message || ""}` : `Failed to pause auto scheduling: ${err?.message || ""}`),
                "error"
            );
        } finally {
            setLoading(false);
        }
    };

    const handleShowTaskHistory = (task: SignTask) => {
        if (!token) return;
        setHistoryTaskName(task.name);
        setHistoryLogs([]);
        setSelectedHistoryKey(null);
        setHistoryLogView("read");
        setHistoryFailureOnly(false);
        setHistoryExpandDetails(false);
        setHistoryLoading(true);
    };


    const selectedHistoryIndex = Math.max(0, historyLogs.findIndex((log, index) => historyKey(log, index) === selectedHistoryKey));
    const selectedHistoryLog = historyLogs[selectedHistoryIndex];

    const handleCopyHistoryText = async (content: string, label: string) => {
        if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
            addToast(clipboardUnsupported, "error");
            return;
        }
        try {
            await navigator.clipboard.writeText(content);
            addToast(isZh ? `已复制${label}` : `${label} copied`, "success");
        } catch (err: any) {
            addToast(err?.message ? `${label}: ${err.message}` : (isZh ? "复制失败" : "Copy failed"), "error");
        }
    };

    const importTaskFromConfig = async (rawConfig: string): Promise<{ ok: boolean; error?: string }> => {
        if (!token || !active.current) return { ok: false, error: "NO_TOKEN" };
        const taskConfig = (rawConfig || "").trim();
        if (!taskConfig) {
            addToast(t("import_empty"), "error");
            return { ok: false, error: t("import_empty") };
        }

        try {
            setLoading(true);
            const result = await importSignTask(taskConfig, undefined, accountName);
            addToast(pasteTaskSuccess(result.task_name), "success");
            await loadData();
            return { ok: true };
        } catch (err: any) {
            const message = err?.message ? `${pasteTaskFailed}: ${err.message}` : pasteTaskFailed;
            addToast(message, "error");
            return { ok: false, error: message };
        } finally {
            setLoading(false);
        }
    };

    const handleCopyTask = async (taskName: string) => {
        if (!token) return;

        try {
            setLoading(true);
            const taskConfig = await exportSignTask(taskName, accountName);
            if (!active.current) return;
            if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
                try {
                    await navigator.clipboard.writeText(taskConfig);
                    addToast(copyTaskSuccess(taskName), "success");
                    return;
                } catch {
                    addToast(copyTaskFallbackManual, "error");
                }
            }
            setCopyTaskDialog({ taskName, config: taskConfig });
        } catch (err: any) {
            const message = err?.message ? `${copyTaskFailed}: ${err.message}` : copyTaskFailed;
            addToast(message, "error");
        } finally {
            setLoading(false);
        }
    };

    const handleCopyTaskConfig = async () => {
        if (!copyTaskDialog) return;
        if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
            addToast(clipboardUnsupported, "error");
            return;
        }
        try {
            setCopyingConfig(true);
            await navigator.clipboard.writeText(copyTaskDialog.config);
            addToast(copyTaskSuccess(copyTaskDialog.taskName), "success");
            setCopyTaskDialog(null);
        } catch (err: any) {
            const message = err?.message ? `${copyTaskFailed}: ${err.message}` : copyTaskFailed;
            addToast(message, "error");
        } finally {
            setCopyingConfig(false);
        }
    };

    const handlePasteDialogImport = async () => {
        setImportingPastedConfig(true);
        const result = await importTaskFromConfig(pasteTaskConfigInput);
        if (result.ok) {
            setShowPasteDialog(false);
            setPasteTaskConfigInput("");
        }
        setImportingPastedConfig(false);
    };

    const handlePasteTask = async () => {
        if (!token) return;

        if (typeof navigator !== "undefined" && navigator.clipboard?.readText) {
            try {
                const taskConfig = (await navigator.clipboard.readText()).trim();
                if (taskConfig) {
                    const result = await importTaskFromConfig(taskConfig);
                    if (result.ok) {
                        return;
                    }
                    setPasteTaskConfigInput(taskConfig);
                    setShowPasteDialog(true);
                    return;
                }
            } catch {
                addToast(clipboardReadFailed, "error");
            }
        } else {
            addToast(clipboardUnsupported, "error");
        }

        setPasteTaskConfigInput("");
        setShowPasteDialog(true);
    };

    const closeCopyTaskDialog = () => {
        if (copyingConfig) {
            return;
        }
        setCopyTaskDialog(null);
    };

    const closePasteTaskDialog = () => {
        if (importingPastedConfig || loading) {
            return;
        }
        setShowPasteDialog(false);
        setPasteTaskConfigInput("");
    };

    const handleCreateTask = async () => {
        if (!token) return;

        if (!newTask.sign_at) {
            addToast(t("cron_required"), "error");
            return;
        }

        let chatId = newTask.chat_id;
        if (newTask.chat_id_manual) {
            chatId = parseInt(newTask.chat_id_manual);
            if (isNaN(chatId)) {
                addToast(t("chat_id_numeric"), "error");
                return;
            }
        }

        if (chatId === 0) {
            addToast(t("select_chat_error"), "error");
            return;
        }

        if (!validateActions(newTask.actions)) return;

        try {
            setLoading(true);
            const fallbackTaskName =
                sanitizeTaskName(newTask.chat_name) ||
                sanitizeTaskName(newTask.chat_id_manual ? `chat_${newTask.chat_id_manual}` : "") ||
                `task_${Date.now()}`;
            const finalTaskName = sanitizeTaskName(newTask.name ?? "") || fallbackTaskName;

            const request: CreateSignTaskRequest = {
                name: finalTaskName,
                account_name: accountName,
                sign_at: newTask.sign_at,
                retry_count: newTask.retry_count,
                chats: [formToChat(newTask)],
                random_seconds: newTask.random_minutes * 60,
                execution_mode: newTask.execution_mode,
                range_start: newTask.range_start,
                range_end: newTask.range_end,
            };

            await createSignTask(request);
            if (!active.current) return;
            addToast(t("create_success"), "success");
            setShowCreateDialog(false);
            setNewTask(initialTaskForm("range"));
            await loadData();
        } catch (err: any) {
            addToast(err?.status === 409
                ? (isZh ? "该账号已有同名任务，请更换名称" : "This account already has a task with that name.")
                : formatErrorMessage("create_failed", err), "error");
        } finally {
            setLoading(false);
        }
    };

    const handleEditTask = (task: SignTask) => {
        setEditingTaskName(task.name);
        setEditingChats(task.chats);
        setEditingChatIndex(0);
        setEditingRandomSeconds(task.random_seconds);
        const chat = task.chats[0];
        setEditTask({
            ...initialTaskForm("fixed"),
            ...(chat && chatToForm(chat)),
            sign_at: task.sign_at,
            random_minutes: Math.round(task.random_seconds / 60),
            retry_count: task.retry_count || 0,
            execution_mode: task.execution_mode || "fixed",
            range_start: task.range_start || "09:00",
            range_end: task.range_end || "18:00",
        });
        setShowEditDialog(true);
    };

    const handleSaveEdit = async () => {
        if (!token) return;

        const chatId = editTask.chat_id || parseInt(editTask.chat_id_manual) || 0;
        if (!chatId) {
            addToast(t("select_chat_error"), "error");
            return;
        }
        if (!validateActions(editTask.actions)) return;

        try {
            setLoading(true);

            const drafts = replaceEditedChat(editingChats, editingChatIndex, editTask);
            const invalidIndex = findInvalidChatIndex(drafts);
            if (invalidIndex !== -1) {
                setEditingChats(drafts);
                setEditingChatIndex(invalidIndex);
                setEditTask(prev => ({ ...prev, ...chatToForm(drafts[invalidIndex]) }));
                addToast(isZh ? `第 ${invalidIndex + 1} 个会话的动作不完整，请补充后保存` : `Complete the actions in chat ${invalidIndex + 1} before saving`, "error");
                return;
            }
            await updateSignTask(editingTaskName, {
                sign_at: editTask.sign_at,
                random_seconds: editingRandomSeconds,
                retry_count: editTask.retry_count,
                chats: drafts,
                execution_mode: editTask.execution_mode,
                range_start: editTask.range_start,
                range_end: editTask.range_end,
            }, accountName);

            addToast(t("update_success"), "success");
            await loadData();
            setShowEditDialog(false);
        } catch (err: any) {
            addToast(formatErrorMessage("update_failed", err), "error");
        } finally {
            setLoading(false);
        }
    };

    const [today, setToday] = useState(() => new Date().toDateString());
    useEffect(() => {
        const now = new Date();
        const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
        const update = () => setToday(new Date().toDateString());
        const timer = setTimeout(update, midnight.getTime() - now.getTime() + 100);
        document.addEventListener("visibilitychange", update);
        return () => {
            clearTimeout(timer);
            document.removeEventListener("visibilitychange", update);
        };
    }, [today]);
    const schedulerMap = useMemo(() => {
        return new Map((schedulerStatus?.sign_tasks ?? []).map((item) => [item.task_name, item]));
    }, [schedulerStatus]);
    const groups = useMemo(() => {
        const result: Record<TaskFilterKey, SignTask[]> = {
            all: tasks, enabled: [], disabled: [], success: [], failed: [], pending: [], unregistered: [],
        };
        for (const task of tasks) {
            result[task.enabled ? "enabled" : "disabled"].push(task);
            const run = task.last_run;
            if (run?.success && new Date(run.time).toDateString() === today) result.success.push(task);
            else if (run?.success === false) result.failed.push(task);
            else if (task.enabled) result.pending.push(task);
            if (task.enabled && schedulerMap.get(task.name)?.job_exists === false) result.unregistered.push(task);
        }
        return result;
    }, [tasks, schedulerMap, today]);
    const filteredTasks = groups[taskFilter];

    if (!token || checking) {
        return <PageLoading fullScreen message={t("loading")} />;
    }

    return (
        <div className="flex min-h-dvh flex-col bg-[var(--bg-primary)] text-[var(--text-primary)]">
            <nav className="navbar">
                <div className="min-w-0 flex flex-1 items-center gap-3">
                    <span className="hidden h-10 w-10 shrink-0 items-center justify-center rounded-2xl bg-[var(--accent)] text-white shadow-sm sm:inline-flex">
                        <Lightning weight="fill" size={20} />
                    </span>
                    <span className="nav-title truncate text-lg font-bold tracking-tight">TG Sign Plus</span>
                </div>
                <div className="top-right-actions shrink-0 flex-nowrap justify-end gap-1 sm:gap-2">
                    <ThemeLanguageToggle />
                    <IconButton aria-label={t("sidebar_settings")} title={t("sidebar_settings")} onClick={() => router.push("/dashboard/settings")}>
                        <Gear weight="bold" size={18} />
                    </IconButton>
                    <IconButton aria-label={t("logout")} title={t("logout")} onClick={logout} danger>
                        <SignOut weight="bold" size={18} />
                    </IconButton>
                </div>
            </nav>

            <main className="main-content !pt-6">
                <div className="space-y-6">
                    <div>
                        <Link href="/dashboard" className="inline-flex items-center gap-2 text-sm font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]">
                            <CaretLeft weight="bold" size={16} />
                            <span>{language === "zh" ? "返回 Dashboard" : "Back to dashboard"}</span>
                        </Link>
                    </div>

                    <section className="glass-panel overflow-hidden">
                    <div className="px-5 py-5 sm:px-6 sm:py-6">
                        <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[var(--text-tertiary)]">
                            {language === "zh" ? "任务工作台" : "Account workspace"}
                        </div>
                        <div className="mt-2 flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                            <div className="min-w-0">
                                <h2 className="truncate text-2xl font-semibold tracking-[-0.03em] text-[var(--text-primary)] sm:text-[30px]" title={accountName}>{accountName}</h2>
                                <div className="mt-3 flex flex-wrap items-center gap-2">
                                    <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)]">
                                        <span className="font-semibold text-[var(--text-primary)]">{tasks.length}</span>
                                        <span className="ml-2">{language === "zh" ? "任务总数" : "Total"}</span>
                                    </div>
                                    <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)]">
                                        <span className="font-semibold text-[var(--text-primary)]">{groups.enabled.length}</span>
                                        <span className="ml-2">{language === "zh" ? "自动调度" : "Auto"}</span>
                                    </div>
                                    <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)]">
                                        <span className="font-semibold text-[var(--text-primary)]">{groups.success.length}</span>
                                        <span className="ml-2">{language === "zh" ? "今日已完成" : "Done today"}</span>
                                    </div>
                                    <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)]">
                                        <span className="font-semibold text-[var(--text-primary)]">{groups.pending.length}</span>
                                        <span className="ml-2">{language === "zh" ? "待完成" : "Pending"}</span>
                                    </div>
                                    <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)]">
                                        <span className="font-semibold text-[var(--text-primary)]">{groups.failed.length}</span>
                                        <span className="ml-2">{language === "zh" ? "失败任务" : "Failed"}</span>
                                    </div>
                                </div>
                            </div>
                            <div className="flex flex-wrap gap-2">
                                <Button
                                    onClick={() => {
                                        setShowEditDialog(false);
                                        setShowCreateDialog(true);
                                    }}
                                    disabled={dialogActionsDisabled}
                                >
                                    <Plus weight="bold" size={16} />
                                    {t("add_task")}
                                </Button>
                                <Button
                                    variant="ghost"
                                    onClick={handlePasteTask}
                                    disabled={dialogActionsDisabled}
                                >
                                    <ClipboardText weight="bold" size={16} />
                                    {pasteTaskTitle}
                                </Button>
                            </div>
                        </div>
                    </div>
                </section>

                <section className="space-y-4">
                    <div className="flex flex-nowrap items-center justify-between gap-3">
                        <div className="min-w-0 flex-1">
                            <div className="flex min-w-0 items-baseline gap-2">
                                <h2 className="shrink-0 text-base font-semibold text-[var(--text-primary)]">{language === "zh" ? "任务列表" : "Task list"}</h2>
                                <div className="min-w-0 truncate text-xs text-[var(--text-tertiary)]">
                                    {language === "zh" ? `${filteredTasks.length} / ${tasks.length}` : `${filteredTasks.length} / ${tasks.length}`}
                                </div>
                            </div>
                            {Boolean(schedulerStatus?.sync_failures) && (
                                <p role="status" className="mt-2 text-sm text-amber-600 dark:text-amber-300">
                                    {isZh
                                        ? `有 ${schedulerStatus?.sync_failures} 个任务调度同步失败，系统将自动重试。`
                                        : `Schedule sync failed for ${schedulerStatus?.sync_failures} task(s). The server will retry automatically.`}
                                </p>
                            )}
                            {Boolean(schedulerStatus?.pending_history) && (
                                <p role="status" className="mt-2 text-sm text-amber-600 dark:text-amber-300">
                                    {isZh
                                        ? `有 ${schedulerStatus?.pending_history} 个任务正在重试保存执行结果，期间不会重复签到。`
                                        : `Retrying history writes for ${schedulerStatus?.pending_history} task(s). Sign-ins will not be repeated.`}
                                </p>
                            )}
                            {runningTaskName ? (
                                <StatusBadge tone="success" className="mt-2 max-w-full px-3 py-1 text-[10px]">
                                    <span className="truncate">
                                        {language === "zh" ? `运行中：${runningTaskName}` : `Running: ${runningTaskName}`}
                                    </span>
                                </StatusBadge>
                            ) : null}
                        </div>
                        <div className="shrink-0">
                            <select
                                id="task-filter-select"
                                value={taskFilter}
                                onChange={(e) => setTaskFilter(e.target.value as TaskFilterKey)}
                                className="h-10 w-[128px] rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-3 text-sm text-[var(--text-primary)] outline-none transition-colors focus:border-[var(--accent)] sm:w-[190px]"
                            >
                                {taskFilterOptions.map((option) => (
                                    <option key={option.value} value={option.value}>
                                        {option.label}
                                    </option>
                                ))}
                            </select>
                        </div>
                    </div>

                    {loading && tasks.length === 0 ? (
                        <div className="w-full py-20 flex flex-col items-center justify-center text-[var(--text-tertiary)]">
                            <Spinner size={40} weight="bold" className="animate-spin mb-4" />
                            <p className="text-xs uppercase tracking-widest font-bold font-mono">{t("loading")}</p>
                        </div>
                    ) : tasks.length === 0 ? (
                        <div className="glass-panel p-5">
                            <EmptyState
                                onClick={() => {
                                    setShowEditDialog(false);
                                    setShowCreateDialog(true);
                                }}
                                icon={<Plus size={40} weight="bold" />}
                                title={t("no_tasks")}
                                description={t("no_tasks_desc")}
                            />
                        </div>
                    ) : filteredTasks.length === 0 ? (
                        <div className="glass-panel p-5">
                            <EmptyState
                                icon={<ListDashes size={40} weight="bold" />}
                                title={filteredEmptyTitle}
                                description={filteredEmptyDesc}
                                action={
                                    <Button variant="secondary" onClick={() => setTaskFilter("all")}>
                                        {isZh ? "全部" : "All"}
                                    </Button>
                                }
                            />
                        </div>
                    ) : (
                        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                            {filteredTasks.map((task) => (
                                <TaskItem
                                    key={task.name}
                                    task={task}
                                    loading={loading}
                                    isRunning={runningTaskName === task.name}
                                    schedulerItem={schedulerMap.get(task.name)}
                                    schedulerTimezone={schedulerStatus?.timezone}
                                    onEdit={handleEditTask}
                                    onRun={handleRunTask}
                                    onToggleEnabled={handleToggleTaskEnabled}
                                    onViewLogs={handleShowTaskHistory}
                                    onCopy={handleCopyTask}
                                    onDelete={setDeleteTaskName}
                                    t={t}
                                    language={language}
                                />
                            ))}
                        </div>
                    )}
                </section>
            </div>
            </main>
            {monitorUnavailable && <div role="status" className="fixed bottom-20 left-4 right-4 z-50 rounded-xl border border-amber-500 bg-[var(--bg-secondary)] p-3 text-sm">
                {isZh ? "暂时无法确认任务状态，正在重试连接；任务可能仍在后台运行。" : "Task status unavailable. Reconnecting; the task may still be running."}
            </div>}
            <AppFooter />
            {toasts && removeToast ? <ToastContainer toasts={toasts} removeToast={removeToast} /> : null}

            <ModalShell
                open={showCreateDialog || showEditDialog}
                title={showCreateDialog ? t("create_task") : `${t("edit_task")}: ${editingTaskName}`}
                description={language === "zh" ? "统一编辑任务的基本信息、调度方式、目标 chat 与动作序列。" : "Edit task basics, scheduling, target chat, and action sequence in one place."}
                onClose={() => {
                    setShowCreateDialog(false);
                    setShowEditDialog(false);
                }}
                className="max-w-xl"
                contentClassName="overflow-y-auto p-3 sm:p-5 custom-scrollbar"
                footer={
                    <div className="flex gap-3">
                        <Button
                            variant="secondary"
                            className="flex-1"
                            onClick={() => {
                                setShowCreateDialog(false);
                                setShowEditDialog(false);
                            }}
                        >
                            {t("cancel")}
                        </Button>
                        <Button
                            className="flex-1"
                            onClick={showCreateDialog ? handleCreateTask : handleSaveEdit}
                            disabled={dialogActionsDisabled}
                        >
                            {loading ? <Spinner className="animate-spin" /> : showCreateDialog ? t("add_task") : t("save_changes")}
                        </Button>
                    </div>
                }
            >
                <div className="space-y-5">
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        {showCreateDialog ? (
                            <FormField label={t("task_name")} htmlFor="task-name-input">
                                <Input
                                    id="task-name-input"
                                    placeholder={taskNamePlaceholder}
                                    value={newTask.name}
                                    onChange={(e) => setNewTask({ ...newTask, name: e.target.value })}
                                />
                            </FormField>
                        ) : (
                            <FormField label={t("task_name")} htmlFor="editing-task-name-input">
                                <Input
                                    id="editing-task-name-input"
                                    value={editingTaskName}
                                    readOnly
                                    aria-readonly="true"
                                />
                            </FormField>
                        )}

                        <div className="space-y-2">
                            <label className={fieldLabelClass}>{t("scheduling_mode")}</label>
                            <select
                                className={selectClassName}
                                value={showCreateDialog ? newTask.execution_mode : editTask.execution_mode}
                                onChange={(e) => {
                                    const mode = e.target.value as "fixed" | "range";
                                    if (showCreateDialog) {
                                        setNewTask({ ...newTask, execution_mode: mode });
                                    } else {
                                        setEditTask({ ...editTask, execution_mode: mode });
                                    }
                                }}
                            >
                                <option value="range">{t("random_range_recommend")}</option>
                                <option value="fixed">{t("fixed_time_cron")}</option>
                            </select>
                        </div>

                        <FormField label={t("retry_count")} htmlFor="task-retry-count">
                            <Input
                                id="task-retry-count"
                                type="text"
                                value={showCreateDialog ? newTask.retry_count : editTask.retry_count}
                                onChange={(e) => {
                                    const raw = parseInt(e.target.value);
                                    const val = Number.isNaN(raw) ? 0 : Math.max(0, raw);
                                    if (showCreateDialog) {
                                        setNewTask({ ...newTask, retry_count: val });
                                    } else {
                                        setEditTask({ ...editTask, retry_count: val });
                                    }
                                }}
                            />
                        </FormField>

                        <div className="min-w-0 space-y-2 md:col-span-2">
                            {(showCreateDialog ? newTask.execution_mode : editTask.execution_mode) === "fixed" ? (
                                <>
                                    <label className={fieldLabelClass}>{t("sign_time_cron")}</label>
                                    <Input
                                        placeholder="0 6 * * *"
                                        value={showCreateDialog ? newTask.sign_at : editTask.sign_at}
                                        onChange={(e) => {
                                            if (showCreateDialog) {
                                                setNewTask({ ...newTask, sign_at: e.target.value });
                                            } else {
                                                setEditTask({ ...editTask, sign_at: e.target.value });
                                            }
                                        }}
                                    />
                                    <div className="mt-1 text-[10px] italic text-[var(--text-tertiary)]">{t("cron_example")}</div>
                                </>
                            ) : (
                                <>
                                    <label className={fieldLabelClass}>{t("time_range")}</label>
                                    <div className="task-time-range grid min-w-0 grid-cols-2 gap-2">
                                        <FormField label={t("start_label")} htmlFor="task-range-start">
                                            <Input
                                                id="task-range-start"
                                                type="time"
                                                aria-label={t("start_label")}
                                                title={t("start_label")}
                                                value={showCreateDialog ? newTask.range_start : editTask.range_start}
                                                onChange={(e) => {
                                                    if (showCreateDialog) {
                                                        setNewTask({ ...newTask, range_start: e.target.value });
                                                    } else {
                                                        setEditTask({ ...editTask, range_start: e.target.value });
                                                    }
                                                }}
                                            />
                                        </FormField>
                                        <FormField label={t("end_label")} htmlFor="task-range-end">
                                            <Input
                                                id="task-range-end"
                                                type="time"
                                                aria-label={t("end_label")}
                                                title={t("end_label")}
                                                value={showCreateDialog ? newTask.range_end : editTask.range_end}
                                                onChange={(e) => {
                                                    if (showCreateDialog) {
                                                        setNewTask({ ...newTask, range_end: e.target.value });
                                                    } else {
                                                        setEditTask({ ...editTask, range_end: e.target.value });
                                                    }
                                                }}
                                            />
                                        </FormField>
                                    </div>
                                    <div className="mt-1 text-[10px] italic text-[var(--text-tertiary)]">{t("random_time_hint")}</div>
                                </>
                            )}
                        </div>
                    </div>

                    {showEditDialog && editingChats.length > 1 && (
                        <FormField label={isZh ? "编辑目标会话" : "Edit target chat"} htmlFor="editing-chat-index">
                            <select id="editing-chat-index" className={selectClassName} value={editingChatIndex}
                                onChange={event => {
                                    try {
                                        const drafts = replaceEditedChat(editingChats, editingChatIndex, editTask);
                                        const index = Number(event.target.value);
                                        setEditingChats(drafts);
                                        setEditingChatIndex(index);
                                        setEditTask(prev => ({ ...prev, ...chatToForm(drafts[index]) }));
                                    } catch (error) { addToast((error as Error).message, "error"); }
                                }}>
                                {editingChats.map((chat, index) => <option key={index} value={index}>{index + 1}. {chat.name || chat.chat_id}</option>)}
                            </select>
                            <p className="mt-2 text-xs text-[var(--text-secondary)]">{isZh ? "保存会保留所有会话，可切换后分别编辑。" : "All chats are preserved. Switch to edit each one."}</p>
                        </FormField>
                    )}
                    <div className="glass-panel !bg-[var(--bg-tertiary)] space-y-4 border-[var(--border-secondary)] p-4">
                        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                            <ChatPicker key={`${accountName}:${showCreateDialog ? "create" : "edit"}`}
                                accountName={accountName}
                                selectedId={showCreateDialog ? newTask.chat_id : editTask.chat_id}
                                onSelect={applyChatSelection}
                                onBusyChange={setRefreshingChats}
                                onError={error => {
                                    if (!handleAccountSessionInvalid(error)) addToast(formatErrorMessage("load_failed", error), "error");
                                }} />

                            <div className="space-y-2">
                                <label className="text-[10px] uppercase tracking-wider text-[var(--text-tertiary)]">{t("manual_chat_id")}</label>
                                <Input
                                    placeholder={t("manual_id_placeholder")}
                                    value={showCreateDialog ? newTask.chat_id_manual : editTask.chat_id_manual}
                                    onChange={(e) => {
                                        if (showCreateDialog) {
                                            setNewTask({ ...newTask, chat_id_manual: e.target.value, chat_id: 0 });
                                        } else {
                                            setEditTask({ ...editTask, chat_id_manual: e.target.value, chat_id: 0 });
                                        }
                                    }}
                                />
                            </div>

                            <div className="space-y-2">
                                <label className="text-[10px] uppercase tracking-wider text-[var(--text-tertiary)]">{t("delete_after")}</label>
                                <Input
                                    type="text"
                                    inputMode="numeric"
                                    placeholder={t("delete_after_placeholder")}
                                    value={showCreateDialog ? newTask.delete_after ?? "" : editTask.delete_after ?? ""}
                                    onChange={(e) => {
                                        const cleaned = e.target.value.replace(/[^0-9]/g, "");
                                        const val = cleaned === "" ? undefined : Number(cleaned);
                                        if (showCreateDialog) {
                                            setNewTask({ ...newTask, delete_after: val });
                                        } else {
                                            setEditTask({ ...editTask, delete_after: val });
                                        }
                                    }}
                                />
                            </div>
                        </div>
                    </div>

                    <TaskActionEditor
                        actions={showCreateDialog ? newTask.actions : editTask.actions}
                        editing={!showCreateDialog}
                        setForm={showCreateDialog ? setNewTask : setEditTask}
                    />
                <TaskAdvancedSettings value={showCreateDialog ? newTask : editTask} isZh={isZh}
                        onChange={patch => showCreateDialog ? setNewTask(prev => ({ ...prev, ...patch })) : setEditTask(prev => ({ ...prev, ...patch }))} />
                </div>
            </ModalShell>

            <ModalShell
                open={Boolean(copyTaskDialog)}
                title={copyTaskDialog ? `${copyTaskDialogTitle}: ${copyTaskDialog.taskName}` : copyTaskDialogTitle}
                description={copyTaskDialogDesc}
                onClose={closeCopyTaskDialog}
                className="max-w-3xl"
                footer={
                    <div className="flex gap-3">
                        <Button variant="secondary" className="flex-1" onClick={closeCopyTaskDialog} disabled={copyingConfig}>
                            {t("close")}
                        </Button>
                        <Button className="flex-1" onClick={handleCopyTaskConfig} disabled={copyingConfig}>
                            {copyingConfig ? <Spinner className="animate-spin" /> : copyConfigAction}
                        </Button>
                    </div>
                }
            >
                <textarea
                    className={cn(textareaClassName, "h-72 font-mono text-xs")}
                    value={copyTaskDialog?.config || ""}
                    readOnly
                />
            </ModalShell>

            <ModalShell
                open={showPasteDialog}
                title={pasteTaskDialogTitle}
                description={pasteTaskDialogDesc}
                onClose={closePasteTaskDialog}
                className="max-w-3xl"
                footer={
                    <div className="flex gap-3">
                        <Button variant="secondary" className="flex-1" onClick={closePasteTaskDialog} disabled={importingPastedConfig || loading}>
                            {t("cancel")}
                        </Button>
                        <Button className="flex-1" onClick={handlePasteDialogImport} disabled={importingPastedConfig || loading}>
                            {importingPastedConfig ? <Spinner className="animate-spin" /> : importTaskAction}
                        </Button>
                    </div>
                }
            >
                <textarea
                    className={cn(textareaClassName, "h-72 font-mono text-xs")}
                    placeholder={pasteTaskDialogPlaceholder}
                    value={pasteTaskConfigInput}
                    onChange={(e) => setPasteTaskConfigInput(e.target.value)}
                />
            </ModalShell>

            <ModalShell
                open={Boolean(deleteTaskName)}
                title={t("delete")}
                description={deleteTaskName ? t("confirm_delete").replace("{name}", deleteTaskName) : t("confirm_delete")}
                onClose={() => {
                    if (!loading) {
                        setDeleteTaskName(null);
                    }
                }}
                className="max-w-md"
                footer={
                    <div className="flex gap-3">
                        <Button variant="secondary" className="flex-1" onClick={() => setDeleteTaskName(null)} disabled={loading}>
                            {t("cancel")}
                        </Button>
                        <Button className="flex-1" onClick={() => deleteTaskName && handleDeleteTask(deleteTaskName)} disabled={loading || !deleteTaskName}>
                            {loading ? <Spinner className="animate-spin" /> : t("delete")}
                        </Button>
                    </div>
                }
            >
                <div className="text-sm text-[var(--text-secondary)]">{deleteTaskName ? `${accountName} · ${deleteTaskName}` : ""}</div>
            </ModalShell>

            <ModalShell
                open={Boolean(historyTaskName)}
                title={historyTaskName ? t("task_history_logs_title").replace("{name}", historyTaskName) : t("task_history_logs")}
                description={historyTaskName ? `${accountName} · ${historyLogs.length} ${language === "zh" ? "条记录" : "records"}` : undefined}
                onClose={() => setHistoryTaskName(null)}
                className="flex h-[94dvh] max-w-[78rem] flex-col sm:h-[88vh]"
                contentClassName="min-h-0 flex-1 max-h-none overflow-hidden bg-[var(--bg-secondary)] p-0"
            >
                {historyLoading ? (
                    <div className="m-4 flex min-h-[260px] flex-col items-center justify-center gap-3 rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-6 text-center text-[var(--text-tertiary)]">
                        <Spinner className="animate-spin" size={16} />
                        <div className="text-sm font-medium text-[var(--text-primary)]">{t("loading")}</div>
                    </div>
                ) : historyLogs.length === 0 ? (
                    <div className="m-4 flex min-h-[260px] items-center justify-center rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-6 text-center text-sm text-[var(--text-tertiary)]">{t("task_history_empty")}</div>
                ) : selectedHistoryLog ? (
                    <div className="grid h-full min-h-0 grid-cols-1 grid-rows-[auto,minmax(0,1fr)] lg:grid-cols-[18rem,minmax(0,1fr)] lg:grid-rows-1">
                        <aside className="flex min-h-0 flex-col border-b border-[var(--border-secondary)] bg-[var(--bg-tertiary)] p-2 lg:border-b-0 lg:border-r lg:p-3">
                            <div className="mb-2 hidden lg:block">
                                <div className="text-xs font-bold uppercase tracking-[0.14em] text-[var(--text-tertiary)]">{isZh ? "历史运行" : "Runs"}</div>
                                <div className="mt-1 text-sm font-semibold text-[var(--text-primary)]">{historyLogs.length} {isZh ? "条记录" : "records"}</div>
                            </div>
                            <div className="flex gap-2 overflow-x-auto custom-scrollbar pb-1 lg:min-h-0 lg:flex-1 lg:flex-col lg:space-y-2 lg:overflow-x-visible lg:overflow-y-auto lg:pb-0 lg:pr-1">
                                {historyLogs.map((log, index) => {
                                    const diagnostics = getHistoryDiagnostics(log, isZh);
                                    const summaryParts = compactRunSummaryParts(log.run_summary, isZh);
                                    const active = index === selectedHistoryIndex;
                                    return (
                                        <button
                                            key={historyKey(log, index)}
                                            type="button"
                                            onClick={() => setSelectedHistoryKey(historyKey(log, index))}
                                            className={cn(
                                                "w-[220px] shrink-0 rounded-2xl border px-3 py-2 text-left transition-colors lg:w-full lg:py-2.5",
                                                active ? "border-[var(--accent)] bg-[var(--accent-muted)]" : "border-[var(--border-secondary)] bg-[var(--bg-primary)] hover:border-[var(--text-tertiary)]"
                                            )}
                                        >
                                            <div className="flex items-center justify-between gap-2">
                                                <span className="font-mono text-xs text-[var(--text-primary)]">{formatFlowDateTime(log.time, language)}</span>
                                                <StatusBadge tone={runSummaryTone(log.run_summary, log.success) as any}>
                                                    {log.run_summary ? runSummaryStatusLabel(log.run_summary, isZh) : (log.success ? t("success") : t("failure"))}
                                                </StatusBadge>
                                            </div>
                                            <div className="mt-1.5 line-clamp-1 text-xs leading-5 text-[var(--text-secondary)] lg:mt-2 lg:line-clamp-2">
                                                {log.message || diagnostics.directReason || (isZh ? "无结果消息" : "No result message")}
                                            </div>
                                            <div className="mt-1.5 text-[10px] text-[var(--text-tertiary)] lg:mt-2">
                                                {diagnostics.completedSteps}/{diagnostics.totalSteps || "-"} {isZh ? "步骤" : "steps"} · {diagnostics.duration}
                                            </div>
                                            {summaryParts.length > 0 ? (
                                                <div className="hidden lg:mt-2 lg:line-clamp-2 lg:block lg:text-[10px] lg:text-[var(--text-tertiary)]">
                                                    {summaryParts.slice(0, 3).join(" · ")}
                                                </div>
                                            ) : null}
                                        </button>
                                    );
                                })}
                            </div>
                        </aside>

                        <section className="flex min-h-0 min-w-0 flex-col">
                            <div className="mx-3 mt-3 flex shrink-0 flex-col gap-2 rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] p-2 md:mx-5 md:mt-5 md:flex-row md:items-center md:justify-between md:p-3">
                                <div className="flex flex-nowrap gap-1 overflow-x-auto custom-scrollbar pb-0.5 md:flex-wrap md:gap-2 md:overflow-visible md:pb-0">
                                    {([
                                        ["read", isZh ? "阅读视图" : "Read"],
                                        ["ai", isZh ? "AI 排查视图" : "AI Debug"],
                                        ["json", isZh ? "原始 JSON" : "Raw JSON"],
                                    ] as Array<[HistoryLogView, string]>).map(([view, label]) => (
                                        <Button key={view} size="sm" variant={historyLogView === view ? "default" : "ghost"} onClick={() => setHistoryLogView(view)}>
                                            {label}
                                        </Button>
                                    ))}
                                </div>
                                <div className="flex flex-nowrap gap-1 overflow-x-auto custom-scrollbar pb-0.5 md:flex-wrap md:gap-2 md:overflow-visible md:pb-0">
                                    {historyLogView === "read" ? (
                                        <>
                                            <Button size="sm" variant={historyFailureOnly ? "default" : "secondary"} onClick={() => setHistoryFailureOnly((value) => !value)}>
                                                {isZh ? "仅看失败点" : "Failures only"}
                                            </Button>
                                            <Button size="sm" variant="secondary" onClick={() => {
                                                setHistoryFailureOnly(false);
                                                setHistoryExpandDetails((value) => !value);
                                            }}>
                                                {historyExpandDetails ? (isZh ? "折叠详情" : "Collapse") : (isZh ? "展开全部" : "Expand all")}
                                            </Button>
                                        </>
                                    ) : historyLogView === "ai" ? (
                                        <Button
                                            size="sm"
                                            onClick={() => historyTaskName && handleCopyHistoryText(formatHistoryForAi({ log: selectedHistoryLog, accountName, taskName: historyTaskName, language, isZh }), isZh ? "AI 排查日志" : "AI debug log")}
                                        >
                                            <Copy weight="bold" size={14} />
                                            {isZh ? "复制 AI 排查日志" : "Copy AI Log"}
                                        </Button>
                                    ) : (
                                        <Button
                                            size="sm"
                                            onClick={() => historyTaskName && handleCopyHistoryText(formatHistoryRawJson(selectedHistoryLog, accountName, historyTaskName), isZh ? "原始日志" : "raw log")}
                                        >
                                            <Copy weight="bold" size={14} />
                                            {isZh ? "复制原始日志" : "Copy Raw"}
                                        </Button>
                                    )}
                                </div>
                            </div>

                            <div className="min-h-0 min-w-0 flex-1 overflow-y-auto [overflow-wrap:anywhere] p-3 custom-scrollbar md:p-5">
                                {historyLogView === "read" ? (
                                <div className="space-y-4">
                                    {selectedHistoryLog.run_summary ? (
                                        <div className="rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-4 py-3">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <StatusBadge tone={runSummaryTone(selectedHistoryLog.run_summary, selectedHistoryLog.success) as any}>
                                                    {runSummaryStatusLabel(selectedHistoryLog.run_summary, isZh)}
                                                </StatusBadge>
                                                <span className="text-sm font-semibold text-[var(--text-primary)]">
                                                    {isZh ? "运行细节" : "Run details"}
                                                </span>
                                            </div>
                                            <div className="mt-3 flex flex-wrap gap-2">
                                                {compactRunSummaryParts(selectedHistoryLog.run_summary, isZh).map((part) => (
                                                    <span key={part} className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-secondary)]">
                                                        {part}
                                                    </span>
                                                ))}
                                                {compactRunSummaryParts(selectedHistoryLog.run_summary, isZh).length === 0 ? (
                                                    <span className="text-xs text-[var(--text-tertiary)]">{isZh ? "暂无额外计数" : "No extra counters"}</span>
                                                ) : null}
                                            </div>
                                        </div>
                                    ) : null}
                                    {selectedHistoryLog.message ? (
                                        <div className="rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-4 py-3 text-sm text-[var(--text-secondary)] break-words">
                                            <span className="font-semibold text-[var(--text-primary)]">{isZh ? "机器人消息：" : "Bot message: "}</span>{selectedHistoryLog.message}
                                        </div>
                                    ) : null}
                                    {selectedHistoryLog.flow_items && selectedHistoryLog.flow_items.length > 0 ? (
                                        <HistoryFlowGroups
                                            flowItems={selectedHistoryLog.flow_items}
                                            isZh={isZh}
                                            language={language}
                                            t={t}
                                            failureOnly={historyFailureOnly}
                                            expandDetails={historyExpandDetails}
                                        />
                                    ) : selectedHistoryLog.flow_logs && selectedHistoryLog.flow_logs.length > 0 ? (
                                        <pre className="whitespace-pre-wrap break-words [overflow-wrap:anywhere] rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] p-4 font-mono text-xs leading-6 text-[var(--text-primary)]">
                                            {selectedHistoryLog.flow_logs.join("\n")}
                                        </pre>
                                    ) : (
                                        <div className="rounded-2xl border border-dashed border-[var(--border-secondary)] bg-[var(--bg-primary)] px-4 py-4 text-sm text-[var(--text-secondary)]">
                                            {selectedHistoryLog.message || t("task_history_no_flow")}
                                        </div>
                                    )}
                                    {selectedHistoryLog.flow_truncated && (
                                        <div className="rounded-2xl border border-amber-500/20 bg-[var(--bg-tertiary)] px-4 py-3 text-xs text-amber-300">
                                            {t("task_history_truncated").replace("{count}", String(selectedHistoryLog.flow_line_count || 0))}
                                        </div>
                                    )}
                                </div>
                            ) : historyLogView === "ai" ? (
                                <pre className="whitespace-pre-wrap break-words [overflow-wrap:anywhere] rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] p-4 font-mono text-xs leading-6 text-[var(--text-primary)]">
                                    {historyTaskName ? formatHistoryForAi({ log: selectedHistoryLog, accountName, taskName: historyTaskName, language, isZh }) : ""}
                                </pre>
                            ) : (
                                <pre className="whitespace-pre-wrap break-words [overflow-wrap:anywhere] rounded-2xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] p-4 font-mono text-xs leading-6 text-[var(--text-primary)]">
                                    {historyTaskName ? formatHistoryRawJson(selectedHistoryLog, accountName, historyTaskName) : ""}
                                </pre>
                            )}
                            </div>
                        </section>
                    </div>
                ) : null}
            </ModalShell>

        </div>
    );
}
