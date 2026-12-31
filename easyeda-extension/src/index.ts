/**
 * Delta · 原理图改版助手 — 嘉立创EDA专业版扩展菜单入口。
 *
 * 该扩展不直接读写工程数据：它只调用本机 Delta 本地桥
 * (`scripts/delta_local_bridge.py`，127.0.0.1:49810，需 6 位配对码配对)：
 *   - 一键只读体检  -> POST /api/action {audit}       （只读全页体检，cloudWrites=0）
 *   - 只读修复预览  -> POST /api/action {fix_preview} （只读候选，不写入）
 *   - 导出签核包    -> POST /api/action {signoff}     （只读编排 + zip + manifest）
 *   - 规则模板市场  -> GET  /market                   （静态市场页）
 * 红线：不调用 eda_order、不写入云工程、不做 PCB 同步。
 */
import extensionConfig from '../extension.json' with { type: 'json' };

const DEFAULT_BASE = 'http://127.0.0.1:49810';
const KEY_TOKEN = 'delta_bridge_token';
const KEY_CSRF = 'delta_bridge_csrf';
const KEY_BASE = 'delta_bridge_base';

interface BridgeConfig {
	base: string;
	token: string;
	csrf: string;
}

function getConfig(): BridgeConfig {
	const base = String(eda.sys_Storage.getExtensionUserConfig(KEY_BASE) || DEFAULT_BASE).replace(/\/+$/, '');
	return {
		base,
		token: String(eda.sys_Storage.getExtensionUserConfig(KEY_TOKEN) || ''),
		csrf: String(eda.sys_Storage.getExtensionUserConfig(KEY_CSRF) || ''),
	};
}

async function saveConfig(c: BridgeConfig): Promise<void> {
	await eda.sys_Storage.setExtensionUserConfig(KEY_BASE, c.base);
	await eda.sys_Storage.setExtensionUserConfig(KEY_TOKEN, c.token);
	await eda.sys_Storage.setExtensionUserConfig(KEY_CSRF, c.csrf);
}

function info(message: string, title = 'Delta'): void {
	eda.sys_Dialog.showInformationMessage(message, title, '知道了');
}

async function postAction(path: string, body: Record<string, unknown>): Promise<{ ok: boolean; status: number; data: any }> {
	const c = getConfig();
	const headers: Record<string, string> = { 'Content-Type': 'application/json' };
	if (c.token) headers.Authorization = `Bearer ${c.token}`;
	if (c.csrf) headers['X-Delta-CSRF'] = c.csrf;
	try {
		const res = await fetch(c.base + path, { method: 'POST', headers, body: JSON.stringify(body) });
		let data: any = null;
		try {
			data = await res.json();
		} catch {
			data = { ok: false, error: `non-JSON response (HTTP ${res.status})` };
		}
		return { ok: res.ok, status: res.status, data };
	} catch (err) {
		return { ok: false, status: 0, data: { ok: false, error: `cannot reach local bridge ${c.base}: ${err}` } };
	}
}

function openInBrowser(url: string): void {
	try {
		// Some EDA extension runtimes expose window.open; otherwise the URL is shown in the dialog.
		if (typeof window !== 'undefined' && typeof (window as any).open === 'function') {
			(window as any).open(url, '_blank');
		}
	} catch {
		// ignore: URL is always shown in the message dialog
	}
}

function needPairing() {
	return getConfig().token.length === 0;
}

export function activate(_status?: string, _arg?: string): void {}

export function deltaPair(): void {
	const c = getConfig();
	eda.sys_Dialog.showInputDialog(
		`请先在仓库根目录运行：python scripts/delta_local_bridge.py\n然后在终端查看 6 位一次性配对码。本地桥地址：${c.base}`,
		'输入 6 位配对码（一次性，默认 10 分钟有效）',
		'Delta · 配对本机服务',
		'text',
		'',
		undefined,
		async (value: any) => {
			const code = String(value || '').trim();
			if (!/^\d{6}$/.test(code)) {
				info('请输入 6 位数字配对码。');
				return;
			}
			try {
				const res = await fetch(c.base + '/api/pair', {
					method: 'POST',
					headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify({ code, client: 'extension' }),
				});
				let data: any;
				try {
					data = await res.json();
				} catch {
					data = { ok: false, error: `HTTP ${res.status}` };
				}
				if (!data.ok) {
					info(`配对失败：${data.error || res.status}\n请确认终端配对码未过期，或重新启动本地桥。`);
					return;
				}
				await saveConfig({ base: c.base, token: data.token, csrf: data.csrf });
				info('配对成功。现在可以使用「一键只读体检 / 只读修复预览 / 导出签核包 / 规则模板市场」。\n\n红线：只读；不写入云工程、不自动下单、不做 PCB 同步。', 'Delta · 配对成功');
			} catch (err) {
				info(`无法连接本地桥 ${c.base}：${err}\n请先在终端运行 scripts/delta_local_bridge.py`);
			}
		},
	);
}

export async function deltaAudit(): Promise<void> {
	if (needPairing()) {
		info('尚未配对：请先点击 Delta → 配对本机服务…');
		return;
	}
	info('正在执行只读全页体检（会临时切页并在结束时恢复，零写入）…');
	const r = await postAction('/api/action', { action: 'audit' });
	if (!r.data.ok) {
		info(`体检失败：\n${String(r.data.stderrTail || r.data.error || '').slice(-400)}`);
		return;
	}
	const res = r.data.result || {};
	info(
		`只读体检完成：\n器件 ${res.components} / 网络 ${res.nets}（范围 ${res.scope}，${res.pagesAudited} 页 / ${res.schematicDocsAudited} 文档）\n候选：封装失步 ${res.desyncCandidates} · 同 MPN 多值 ${res.mpnValueCandidates} · 缺采购字段 ${res.missingProcurement}\n云端写入：${res.cloudWrites}\n\n报告：${r.data.reportUrl}`,
		'Delta · 只读体检完成',
	);
	if (r.data.reportUrl) openInBrowser(r.data.reportUrl);
}

export async function deltaFixPreview(): Promise<void> {
	if (needPairing()) {
		info('尚未配对：请先点击 Delta → 配对本机服务…');
		return;
	}
	const r = await postAction('/api/action', { action: 'fix_preview' });
	if (!r.data.ok) {
		info(`修复预览失败：\n${String(r.data.stderrTail || r.data.error || '').slice(-400)}`);
		return;
	}
	const c = r.data.result?.counts || {};
	info(
		`只读修复预览完成（不写入）：\n总项 ${c.totalItems} · 候选可用 ${c.candidateFound} · 可自动项 ${c.autoCandidates} · 需人工 ${(c.manualReview || 0) + (c.needsManualInput || 0)} · 跳过 ${c.skipped}\n\n预览：${r.data.previewUrl}`,
		'Delta · 修复预览',
	);
	if (r.data.previewUrl) openInBrowser(r.data.previewUrl);
}

export async function deltaSignoff(): Promise<void> {
	if (needPairing()) {
		info('尚未配对：请先点击 Delta → 配对本机服务…');
		return;
	}
	info('正在生成只读签核包（只读体检/规则评估/异常确认单/网表/BOM/DRC；不调用 eda_order）…');
	const r = await postAction('/api/action', { action: 'signoff' });
	if (!r.data.ok) {
		info(`签核包生成失败：\n${String(r.data.stderrTail || r.data.error || '').slice(-400)}`);
		return;
	}
	const res = r.data.result || {};
	info(`签核包已生成：\n${res.zipPath || ''}\nSHA-256：${res.zipSha256 || ''}`, 'Delta · 签核包');
}

export function deltaRulesMarket(): void {
	const c = getConfig();
	const url = `${c.base}/market`;
	info(`规则模板市场（静态页，只读）：\n${url}\n\n需本地桥在运行；如未配对也可直接打开。`, 'Delta · 规则模板市场');
	openInBrowser(url);
}

export function deltaAbout(): void {
	info(
		`Delta · 原理图改版助手 v${extensionConfig.version}\n\n` +
			'本扩展只调用本机 Delta 本地桥（scripts/delta_local_bridge.py），不直接读写工程：\n' +
			'• 配对本机服务：6 位一次性配对码（终端显示），Bearer + CSRF\n' +
			'• 一键只读体检 / 只读修复预览 / 导出签核包 / 规则模板市场\n' +
			'• 报告页“在 EDA 中定位”：高亮选中并缩放，仅视图，不改数据\n\n' +
			'红线：不写入云工程、不调用 eda_order 下单、不做自动 PCB 同步；\n' +
			'云端只读链不提供事务/回滚；修复候选与规则命中均需人工确认。',
		'Delta · 关于 / 边界',
	);
}
