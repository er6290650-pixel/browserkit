/**
 * The three model-facing DSH tools. Each is a thin protocol conversion over the
 * browserkit daemon's local HTTP API (/open, /action, /close).
 */
import { defineTool } from '@deepseek-ai/dsh-tools';
import { postDaemon } from './daemon.js';
const output = {
    schema: { type: 'json' },
    render: (_args, value) => [
        { type: 'text', text: JSON.stringify(value) ?? 'null' },
    ],
};
function profileOf(profile, fallback) {
    const value = profile?.trim();
    return value ? value : fallback;
}
export function createBrowserkitTools(config) {
    const open = defineTool({
        name: 'bk_open',
        description: '在 browserkit daemon 中打开（或复用）一个浏览器会话，可同时访问 URL。等价于 browserkit MCP 的 browser_open / POST /open。' +
            '返回 browserkit 原始结果（成功时含 profile、url、title、首屏 refs 等）；daemon 未启动时返回 ADAPTER_DAEMON_UNREACHABLE，本工具不会自动启停 daemon。',
        parameters: {
            profile: { type: 'string', description: 'browserkit profile；不传使用插件配置的默认 profile（ephemeral=true 时仅显式传入才发送）' },
            url: { type: 'string', description: '可选，打开后立即访问的 http/https URL' },
            engine: { type: 'string', enum: ['camoufox', 'chromium'], description: '可选，浏览器引擎；不传由 browserkit 按 profile 决定' },
            headless: { type: 'boolean', description: '可选，是否无头运行' },
            ephemeral: { type: 'boolean', description: '可选，使用临时 profile（关闭后自动清理；不能与已有持久 profile 混用）' },
        },
        output,
        timeoutMs: config.timeoutMs + 5000,
        async execute(args, exec) {
            const payload = {};
            if (args.ephemeral) {
                if (typeof args.profile === 'string' && args.profile.trim())
                    payload.profile = args.profile.trim();
                payload.ephemeral = true;
            }
            else {
                payload.profile = profileOf(args.profile, config.profile);
            }
            if (typeof args.url === 'string' && args.url.trim())
                payload.url = args.url.trim();
            if (args.engine !== undefined)
                payload.engine = args.engine;
            if (args.headless !== undefined)
                payload.headless = args.headless;
            return postDaemon(config, '/open', payload, exec.signal);
        },
    });
    const snap = defineTool({
        name: 'bk_snap',
        description: '获取 browserkit 当前页面快照：url/title + 可交互元素 refs + 可选正文。等价于 browserkit MCP 的 browser_snapshot / POST /action(action=snapshot)。' +
            '返回 browserkit 原始结果；页面变化后 ref 会重新编号。',
        parameters: {
            profile: { type: 'string', description: 'browserkit profile；不传使用插件配置的默认 profile' },
            max_refs: { type: 'number', description: '可选，最多返回多少个可交互元素 ref' },
            max_text: { type: 'number', description: '可选，正文最大字符数' },
            include_text: { type: 'boolean', description: '可选，是否包含正文（false 可降低上下文占用）' },
            text_offset: { type: 'number', description: '可选，正文分页起始偏移' },
        },
        output,
        timeoutMs: config.timeoutMs + 5000,
        async execute(args, exec) {
            const payload = {
                profile: profileOf(args.profile, config.profile),
                action: 'snapshot',
            };
            if (args.max_refs !== undefined)
                payload.max_refs = args.max_refs;
            if (args.max_text !== undefined)
                payload.max_text = args.max_text;
            if (args.include_text !== undefined)
                payload.include_text = args.include_text;
            if (args.text_offset !== undefined)
                payload.text_offset = args.text_offset;
            return postDaemon(config, '/action', payload, exec.signal);
        },
    });
    const close = defineTool({
        name: 'bk_close',
        description: '关闭 browserkit 会话（等价于 browserkit MCP 的 browser_close / POST /close）。默认保留阶段保护；确认要立即关闭时传 force=true。' +
            '返回 browserkit 原始结果；不会停止 daemon 本身。',
        parameters: {
            profile: { type: 'string', description: 'browserkit profile；不传使用插件配置的默认 profile' },
            force: { type: 'boolean', description: '可选，跳过访问验证/提交中等阶段保护，立即关闭' },
        },
        output,
        timeoutMs: config.timeoutMs + 5000,
        async execute(args, exec) {
            const payload = {
                profile: profileOf(args.profile, config.profile),
            };
            if (args.force)
                payload.force = true;
            return postDaemon(config, '/close', payload, exec.signal);
        },
    });
    return [open, snap, close];
}
