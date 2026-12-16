import type { Dispatch, SetStateAction } from "react";
import { DotsThreeVertical, MathOperations, Robot, Trash } from "@phosphor-icons/react";
import { IconButton } from "../../../components/ui/icon-button";
import { Input } from "../../../components/ui/input";
import { Button } from "../../../components/ui/button";
import { useLanguage } from "../../../context/LanguageContext";
import { WAIT_MIN, WAIT_MAX } from "../../../lib/api/generated";
import { cn } from "../../../lib/utils";
import {
    type ActionTypeOption, type TaskFormAction, type TaskFormState, DICE_OPTIONS,
    defaultTaskAction, isSuccessAssertionAction, isValidWaitSeconds, toSuccessKeywords,
} from "./task-form";

const toActionTypeOption = (action: TaskFormAction): ActionTypeOption => {
    const actionId = Number(action?.action);
    if (actionId === 1) return "1";
    if (actionId === 3) return "3";
    if (actionId === 2) return "2";
    if (actionId === 4 || actionId === 6) return "ai_vision";
    if (actionId === 5 || actionId === 7) return "ai_logic";
    if (actionId === 8) return "ai_poetry";
    if (actionId === 9) return "assert_success";
    if (actionId === 10) return "wait";
    return "1";
};

export function TaskActionEditor({ actions, editing, setForm }: {
    actions: TaskFormAction[];
    editing: boolean;
    setForm: Dispatch<SetStateAction<TaskFormState>>;
}) {
    const { language, t } = useLanguage();
    const isZh = language === "zh";
    const selectClassName = "flex h-10 w-full rounded-[12px] border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-4 py-2 text-sm text-[var(--text-primary)] transition-all duration-150 focus-visible:outline-none focus-visible:border-[var(--accent)] focus-visible:ring-2 focus-visible:ring-[var(--accent-muted)] disabled:cursor-not-allowed disabled:opacity-50";
    const sendTextLabel = isZh ? "\u53D1\u9001\u6587\u672C\u6D88\u606F" : "Send Text Message";
    const clickTextButtonLabel = isZh ? "\u70B9\u51FB\u6587\u5B57\u6309\u94AE" : "Click Text Button";
    const sendDiceLabel = isZh ? "\u53D1\u9001\u9AB0\u5B50" : "Send Dice";
    const aiVisionLabel = isZh ? "AI\u8BC6\u56FE" : "AI Vision";
    const aiCalcLabel = isZh ? "AI\u8BA1\u7B97" : "AI Calculate";
    const aiPoetryLabel = isZh ? "AI\u586B\u8BD7" : "AI Poetry Fill";
    const assertSuccessLabel = isZh ? "\u6210\u529F\u5224\u5B9A" : "Success Assertion";
    const sendTextPlaceholder = isZh ? "\u53D1\u9001\u7684\u6587\u672C\u5185\u5BB9" : "Text to send";
    const clickButtonPlaceholder = isZh ? "\u8F93\u5165\u6309\u94AE\u6587\u5B57\uFF0C\u4E0D\u8981\u8868\u60C5\uFF01" : "Button text to click, no emoji";
    const assertSuccessPlaceholder = isZh ? "\u591A\u4E2A\u5173\u952E\u5B57\u7528 # \u5206\u9694" : "Separate keywords with #";
    const aiVisionSendModeLabel = isZh ? "\u8BC6\u56FE\u540E\u53D1\u6587\u672C" : "Vision -> Send Text";
    const aiVisionClickModeLabel = isZh ? "\u8BC6\u56FE\u540E\u70B9\u6309\u94AE" : "Vision -> Click Button";
    const aiVisionCaptionPatternPlaceholder = isZh ? "caption 正则，如：请输入验证码" : "Caption regex, e.g. captcha";
    const aiVisionCaptchaLengthsPlaceholder = isZh ? "长度，如：4 或 4,5" : "Lengths, e.g. 4 or 4,5";
    const aiVisionCaptchaCharsetPlaceholder = isZh ? "允许字符，如：A-Z0-9" : "Allowed chars, e.g. A-Z0-9";
    const aiCalcSendModeLabel = isZh ? "\u8BA1\u7B97\u540E\u53D1\u6587\u672C" : "Math -> Send Text";
    const aiCalcClickModeLabel = isZh ? "\u8BA1\u7B97\u540E\u70B9\u6309\u94AE" : "Math -> Click Button";
    const aiPoetryClickModeLabel = isZh ? "\u586B\u8BD7\u540E\u70B9\u6309\u94AE" : "Poetry Fill -> Click Button";

    function addAction() {
        setForm(prev => ({ ...prev, actions: [...prev.actions, defaultTaskAction()] }));
    }

    function removeAction(index: number) {
        setForm(prev => {
            if (editing && prev.actions.length <= 1) return prev;
            return { ...prev, actions: prev.actions.filter((_, i) => i !== index) };
        });
    }

    function updateAction(index: number, update: (action: TaskFormAction) => TaskFormAction) {
        setForm(prev => {
            if (!prev.actions[index]) return prev;
            const next = [...prev.actions];
            next[index] = update(next[index]);
            return { ...prev, actions: next };
        });
    }

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-[var(--text-tertiary)]">
                    <DotsThreeVertical weight="bold" />
                    {t("action_sequence")}
                </h3>
                <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={addAction}
                >
                    + {t("add_action")}
                </Button>
            </div>

            <div className="flex flex-col gap-3">
                {actions.map((action, index) => (
                    <div key={index} className="task-action grid min-w-0 grid-cols-[1.5rem_minmax(0,1fr)_2.5rem] items-start gap-3 rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-primary)] p-3 animate-scale-in">
                        <div className="flex h-10 w-6 shrink-0 items-center justify-center border-r border-[var(--border-secondary)] font-mono text-[10px] font-bold text-[var(--text-tertiary)]">
                            {index + 1}
                        </div>
                        <select
                            className={cn(selectClassName, "min-w-0")}
                            aria-label={isZh ? `动作 ${index + 1} 类型` : `Action ${index + 1} type`}
                            value={toActionTypeOption(action)}
                            onChange={(e) => {
                                const selectedType = e.target.value as ActionTypeOption;
                                updateAction(index, (currentAction) => {
                                    const currentActionId = currentAction.action;
                                    const currentText = "text" in currentAction ? currentAction.text : "";
                                    const currentDice = "dice" in currentAction ? currentAction.dice : DICE_OPTIONS[0];
                                    const currentKeywords = "keywords" in currentAction ? currentAction.keywords : [];
                                    const currentRawInput = isSuccessAssertionAction(currentAction)
                                        ? currentAction.raw_input
                                        : currentKeywords.join(" # ");
                                    if (selectedType === "wait") {
                                        return { action: 10, seconds: currentAction.action === 10 ? currentAction.seconds : 5 };
                                    }
                                    if (selectedType === "1") {
                                        return { action: 1, text: currentText };
                                    }
                                    if (selectedType === "3") {
                                        return { action: 3, text: currentText };
                                    }
                                    if (selectedType === "2") {
                                        return { action: 2, dice: currentDice };
                                    }
                                    if (selectedType === "ai_vision") {
                                        const nextActionId = currentActionId === 4 || currentAction.action === 6 ? currentActionId : 6;
                                        if (nextActionId === 6) {
                                            return currentAction.action === 6 ? currentAction : { action: 6 };
                                        }
                                        return { action: 4 };
                                    }
                                    if (selectedType === "ai_poetry") {
                                        return { action: 8 };
                                    }
                                    if (selectedType === "assert_success") {
                                        return {
                                            action: 9,
                                            keywords: currentKeywords,
                                            raw_input: currentRawInput,
                                        };
                                    }
                                    const nextActionId = currentActionId === 5 || currentActionId === 7 ? currentActionId : 5;
                                    return { action: nextActionId };
                                });
                            }}
                        >
                            <option value="wait">{language === "zh" ? "等待" : "Wait"}</option>
                            <option value="1">{sendTextLabel}</option>
                            <option value="3">{clickTextButtonLabel}</option>
                            <option value="2">{sendDiceLabel}</option>
                            <option value="ai_vision">{aiVisionLabel}</option>
                            <option value="ai_logic">{aiCalcLabel}</option>
                            <option value="ai_poetry">{aiPoetryLabel}</option>
                            <option value="assert_success">{assertSuccessLabel}</option>
                        </select>

                        <div className="task-action-fields col-span-3 min-w-0 sm:col-span-2 sm:col-start-2">
                            {action.action === 10 ? (
                                <label className="flex items-center gap-2">
                                    <Input
                                        type="number"
                                        min={WAIT_MIN}
                                        max={WAIT_MAX}
                                        step={1}
                                        aria-label={language === "zh" ? "等待秒数" : "Wait seconds"}
                                        aria-invalid={!isValidWaitSeconds(action.seconds)}
                                        className="h-10"
                                        value={Number.isNaN(action.seconds) ? "" : action.seconds}
                                        onChange={(e) => updateAction(index, () => ({ action: 10, seconds: e.target.valueAsNumber }))}
                                    />
                                    <span className="shrink-0 text-xs text-[var(--text-secondary)]">{language === "zh" ? `秒（${WAIT_MIN}–${WAIT_MAX}）` : `seconds (${WAIT_MIN}–${WAIT_MAX})`}</span>
                                </label>
                            ) : null}
                            {action.action === 1 || action.action === 3 ? (
                                <Input
                                    placeholder={action.action === 1 ? sendTextPlaceholder : clickButtonPlaceholder}
                                    className="h-10"
                                    value={action.text || ""}
                                    onChange={(e) => {
                                        updateAction(index, (currentAction) => ({
                                            ...currentAction,
                                            text: e.target.value,
                                        }));
                                    }}
                                />
                            ) : null}

                            {action.action === 2 ? (
                                <div className="flex flex-wrap items-center gap-2">
                                    {DICE_OPTIONS.map((d) => (
                                        <Button
                                            key={d}
                                            type="button"
                                            variant="secondary"
                                            className={cn(
                                                "h-10 w-10 shrink-0 rounded-xl px-0 text-lg",
                                                (action.dice === d)
                                                    ? "border-[var(--accent)] bg-[var(--accent-muted)] text-[var(--accent)] hover:bg-[var(--accent-muted)]"
                                                    : ""
                                            )}
                                            onClick={() => {
                                                updateAction(index, (currentAction) => ({
                                                    ...currentAction,
                                                    dice: d,
                                                }));
                                            }}
                                        >
                                            {d}
                                        </Button>
                                    ))}
                                </div>
                            ) : null}

                            {action.action === 4 || action.action === 6 ? (
                                <div className="flex min-h-10 items-center gap-2 rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-3">
                                    <Robot weight="fill" size={16} className="text-[#8183ff]" />
                                    <select
                                        className={cn(selectClassName, "h-10 min-w-0 flex-1 py-0 text-xs")}
                                        value={action.action === 4 ? "click" : "send"}
                                        onChange={(e) => {
                                            const nextActionId = e.target.value === "click" ? 4 : 6;
                                            updateAction(index, (currentAction) => {
                                                if (nextActionId === 6) {
                                                    return currentAction.action === 6 ? currentAction : { action: 6 };
                                                }
                                                return { action: 4 };
                                            });
                                        }}
                                    >
                                        <option value="send">{aiVisionSendModeLabel}</option>
                                        <option value="click">{aiVisionClickModeLabel}</option>
                                    </select>
                                </div>
                            ) : null}

                            {action.action === 6 ? (
                                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_120px]">
                                    <Input
                                        className="h-9 text-xs"
                                        placeholder={aiVisionCaptionPatternPlaceholder}
                                        value={action.caption_pattern || ""}
                                        onChange={(e) => {
                                            updateAction(index, (currentAction) => ({
                                                action: 6,
                                                caption_pattern: e.target.value,
                                                captcha_lengths: currentAction.action === 6 ? currentAction.captcha_lengths || [] : [],
                                                captcha_charset: currentAction.action === 6 ? currentAction.captcha_charset || "" : "",
                                                captcha_case: currentAction.action === 6 ? currentAction.captcha_case || "preserve" : "preserve",
                                                reply_to_message: currentAction.action === 6 ? Boolean(currentAction.reply_to_message) : false,
                                            }));
                                        }}
                                    />
                                    <Input
                                        className="h-9 text-xs"
                                        inputMode="numeric"
                                        placeholder={aiVisionCaptchaLengthsPlaceholder}
                                        value={(action.captcha_lengths || []).join(",")}
                                        onChange={(e) => {
                                            const lengths = e.target.value
                                                .split(/[,#\s]+/)
                                                .map((item) => parseInt(item, 10))
                                                .filter((item) => Number.isInteger(item) && item > 0);
                                            updateAction(index, (currentAction) => ({
                                                action: 6,
                                                caption_pattern: currentAction.action === 6 ? currentAction.caption_pattern || "" : "",
                                                captcha_lengths: lengths,
                                                captcha_charset: currentAction.action === 6 ? currentAction.captcha_charset || "" : "",
                                                captcha_case: currentAction.action === 6 ? currentAction.captcha_case || "preserve" : "preserve",
                                                reply_to_message: currentAction.action === 6 ? Boolean(currentAction.reply_to_message) : false,
                                            }));
                                        }}
                                    />
                                    <Input
                                        className="h-9 text-xs"
                                        placeholder={aiVisionCaptchaCharsetPlaceholder}
                                        value={action.captcha_charset || ""}
                                        onChange={(e) => {
                                            updateAction(index, (currentAction) => ({
                                                action: 6,
                                                caption_pattern: currentAction.action === 6 ? currentAction.caption_pattern || "" : "",
                                                captcha_lengths: currentAction.action === 6 ? currentAction.captcha_lengths || [] : [],
                                                captcha_charset: e.target.value,
                                                captcha_case: currentAction.action === 6 ? currentAction.captcha_case || "preserve" : "preserve",
                                                reply_to_message: currentAction.action === 6 ? Boolean(currentAction.reply_to_message) : false,
                                            }));
                                        }}
                                    />
                                    <select
                                        className={cn(selectClassName, "h-9 py-0 text-xs")}
                                        value={action.captcha_case || "preserve"}
                                        onChange={(e) => {
                                            const captchaCase = e.target.value as "preserve" | "upper" | "lower";
                                            updateAction(index, (currentAction) => ({
                                                action: 6,
                                                caption_pattern: currentAction.action === 6 ? currentAction.caption_pattern || "" : "",
                                                captcha_lengths: currentAction.action === 6 ? currentAction.captcha_lengths || [] : [],
                                                captcha_charset: currentAction.action === 6 ? currentAction.captcha_charset || "" : "",
                                                captcha_case: captchaCase,
                                                reply_to_message: currentAction.action === 6 ? Boolean(currentAction.reply_to_message) : false,
                                            }));
                                        }}
                                    >
                                        <option value="preserve">{isZh ? "保持大小写" : "Preserve case"}</option>
                                        <option value="upper">{isZh ? "转大写" : "Uppercase"}</option>
                                        <option value="lower">{isZh ? "转小写" : "Lowercase"}</option>
                                    </select>
                                    <label className="flex h-9 items-center gap-2 rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-3 text-xs text-[var(--text-secondary)] sm:col-span-2">
                                        <input
                                            type="checkbox"
                                            className="h-4 w-4 accent-primary"
                                            checked={Boolean(action.reply_to_message)}
                                            onChange={(e) => {
                                                updateAction(index, (currentAction) => ({
                                                    action: 6,
                                                    caption_pattern: currentAction.action === 6 ? currentAction.caption_pattern || "" : "",
                                                    captcha_lengths: currentAction.action === 6 ? currentAction.captcha_lengths || [] : [],
                                                    captcha_charset: currentAction.action === 6 ? currentAction.captcha_charset || "" : "",
                                                    captcha_case: currentAction.action === 6 ? currentAction.captcha_case || "preserve" : "preserve",
                                                    reply_to_message: e.target.checked,
                                                }));
                                            }}
                                        />
                                        {isZh ? "回复到验证码图片消息" : "Reply to captcha image"}
                                    </label>
                                </div>
                            ) : null}

                            {action.action === 5 || action.action === 7 ? (
                                <div className="flex min-h-10 items-center gap-2 rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-3">
                                    <MathOperations weight="fill" size={16} className="text-amber-400" />
                                    <select
                                        className={cn(selectClassName, "h-10 min-w-0 flex-1 py-0 text-xs")}
                                        value={action.action === 7 ? "click" : "send"}
                                        onChange={(e) => {
                                            const nextActionId = e.target.value === "click" ? 7 : 5;
                                            updateAction(index, (currentAction) => ({
                                                ...currentAction,
                                                action: nextActionId,
                                            }));
                                        }}
                                    >
                                        <option value="send">{aiCalcSendModeLabel}</option>
                                        <option value="click">{aiCalcClickModeLabel}</option>
                                    </select>
                                </div>
                            ) : null}

                            {action.action === 8 ? (
                                <div className="flex min-h-10 items-center gap-2 rounded-xl border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-3">
                                    <Robot weight="fill" size={16} className="text-fuchsia-300" />
                                    <div className="min-w-0 py-2 text-xs font-medium text-[var(--text-secondary)]">{aiPoetryClickModeLabel}</div>
                                </div>
                            ) : null}

                            {action.action === 9 ? (
                                <div className="grid grid-cols-1 gap-2">
                                    <Input
                                        placeholder={assertSuccessPlaceholder}
                                        className="h-10"
                                        value={action.raw_input}
                                        onChange={(e) => {
                                            const rawInput = e.target.value;
                                            updateAction(index, (currentAction) => ({
                                                ...(isSuccessAssertionAction(currentAction) ? currentAction : { action: 9, keywords: [], raw_input: "" }),
                                                action: 9,
                                                raw_input: rawInput,
                                                keywords: toSuccessKeywords(rawInput),
                                            }));
                                        }}
                                    />
                                </div>
                            ) : null}
                        </div>

                        <IconButton
                            type="button"
                            onClick={() => removeAction(index)}
                            activeTone="danger"
                            className="col-start-3 row-start-1 shrink-0 !h-10 !w-10 bg-[var(--danger-muted)]"
                            aria-label={t("delete")}
                            title={t("delete")}
                        >
                            <Trash weight="bold" size={16} />
                        </IconButton>
                    </div>
                ))}
            </div>
        </div>
    );
}
