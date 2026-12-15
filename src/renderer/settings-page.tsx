import { ModelSettings } from './model-settings';

export function SettingsPage({ connected }: { connected: boolean }) {
  return <section className="content-page settings-page" aria-labelledby="settings-title">
    <div className="page-heading"><h1 id="settings-title">模型设置</h1></div>
    {connected ? <ModelSettings /> : <p className="model-offline" role="status">连接本机服务后即可查看和修改模型设置。</p>}
  </section>;
}
