import React, { useEffect, useState } from 'react';

interface RunSummary {
  run_id: string;
  project_name: string;
  prompt: string;
  status: string;
  created_at: string;
}

interface TaskNode {
  task_id: string;
  name: string;
  description: string;
  status: string;
  assigned_agent_id?: string;
  dependencies: string[];
  estimated_complexity: string;
  expected_outputs: string[];
}

interface AgentSpec {
  agent_id: string;
  name: string;
  role: string;
  allowed_tools: string[];
  model_config_spec: { litellm_model: string; provider: string };
}

interface ExecutionEvent {
  event_id: string;
  timestamp: string;
  event_type: string;
  task_id?: string;
  message: string;
}

interface ApprovalRequest {
  approval_id: string;
  task_id: string;
  agent_id: string;
  details: string;
}

interface WorkspaceFile {
  path: string;
  size_bytes: number;
}

interface RunDetail {
  run: RunSummary & { workspace_path?: string };
  dag: { version: number; tasks: TaskNode[]; notes?: string } | null;
  parallel_layers: string[][];
  agents: AgentSpec[];
  events: ExecutionEvent[];
  report: {
    status: string;
    deliverables: string[];
    kpis: Record<string, number>;
  } | null;
  pending_approvals: ApprovalRequest[];
}

export default function App() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [projectName, setProjectName] = useState('my-dag-app');
  const [prompt, setPrompt] = useState('');
  const [autoApprove, setAutoApprove] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [files, setFiles] = useState<WorkspaceFile[]>([]);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<string>('');

  const loadRuns = async () => {
    const res = await fetch('/api/runs');
    if (res.ok) {
      const data: RunSummary[] = await res.json();
      setRuns(data);
      if (!selectedRunId && data.length > 0) {
        setSelectedRunId(data[0].run_id);
      }
    }
  };

  const loadDetail = async (runId: string) => {
    const res = await fetch(`/api/runs/${runId}`);
    if (res.ok) {
      setDetail(await res.json());
    }
    const filesRes = await fetch(`/api/runs/${runId}/files`);
    if (filesRes.ok) {
      const fdata = await filesRes.json();
      setFiles(fdata.files || []);
    }
  };

  const openFile = async (runId: string, relPath: string) => {
    setSelectedFile(relPath);
    const res = await fetch(`/api/runs/${runId}/files/content?path=${encodeURIComponent(relPath)}`);
    if (res.ok) {
      const data = await res.json();
      setFileContent(data.content || '');
    } else {
      setFileContent('Unable to read file.');
    }
  };

  useEffect(() => {
    loadRuns();
    const timer = setInterval(loadRuns, 4000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!selectedRunId) return;
    setSelectedFile(null);
    setFileContent('');
    loadDetail(selectedRunId);

    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${window.location.host}/ws/runs/${selectedRunId}`);
    ws.onmessage = () => {
      loadDetail(selectedRunId);
    };
    const poll = setInterval(() => loadDetail(selectedRunId), 3000);
    return () => {
      ws.close();
      clearInterval(poll);
    };
  }, [selectedRunId]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim()) return;
    setSubmitting(true);
    try {
      const res = await fetch('/api/runs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prompt,
          project_name: projectName || 'generated-project',
          auto_approve: autoApprove,
        }),
      });
      if (res.ok) {
        const created = await res.json();
        setPrompt('');
        await loadRuns();
        setSelectedRunId(created.run_id);
      }
    } finally {
      setSubmitting(false);
    }
  };

  const decideApproval = async (approvalId: string, approved: boolean) => {
    if (!selectedRunId) return;
    await fetch(`/api/runs/${selectedRunId}/approvals/${approvalId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved }),
    });
    loadDetail(selectedRunId);
  };

  const taskById = new Map<string, TaskNode>();
  detail?.dag?.tasks.forEach((t) => taskById.set(t.task_id, t));

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">Dynamic DAG Coding Agent</div>
        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <input
            value={projectName}
            onChange={(e) => setProjectName(e.target.value)}
            placeholder="Project name"
          />
          <textarea
            rows={4}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Describe the software project to build..."
          />
          <label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6 }}>
            <input
              type="checkbox"
              style={{ width: 'auto' }}
              checked={autoApprove}
              onChange={(e) => setAutoApprove(e.target.checked)}
            />
            Auto-approve sensitive commands
          </label>
          <button type="submit" disabled={submitting}>
            {submitting ? 'Starting...' : 'Launch Dynamic Run'}
          </button>
        </form>

        <div style={{ marginTop: 8, overflowY: 'auto' }}>
          <div style={{ fontSize: 12, color: '#94a3b8', marginBottom: 8 }}>Recent Runs</div>
          {runs.map((r) => (
            <div
              key={r.run_id}
              className={`run-item ${selectedRunId === r.run_id ? 'active' : ''}`}
              onClick={() => setSelectedRunId(r.run_id)}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <strong style={{ fontSize: 13 }}>{r.project_name}</strong>
                <span className={`badge status-${r.status}`}>{r.status}</span>
              </div>
              <div style={{ fontSize: 11, color: '#94a3b8', marginTop: 4 }}>{r.run_id}</div>
            </div>
          ))}
        </div>
      </aside>

      <main className="main">
        {!detail ? (
          <div className="card">
            <h2>Welcome</h2>
            <p style={{ color: '#94a3b8', fontSize: 14 }}>
              Submit a software development request on the left to dynamically generate a DAG, specialized subagents, and live execution trace.
            </p>
          </div>
        ) : (
          <>
            <div className="card" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <h2 style={{ marginBottom: 4 }}>
                  {detail.run.project_name}{' '}
                  <span style={{ color: '#64748b', fontWeight: 400 }}>({detail.run.run_id})</span>
                </h2>
                <div style={{ fontSize: 12, color: '#94a3b8' }}>
                  Workspace: <code>{detail.run.workspace_path || 'initializing...'}</code>
                </div>
              </div>
              <span className={`badge status-${detail.run.status}`}>{detail.run.status}</span>
            </div>

            {detail.pending_approvals.length > 0 && (
              <div className="card" style={{ borderColor: '#dc2626' }}>
                <h3>Pending Approvals (BR-14)</h3>
                {detail.pending_approvals.map((a) => (
                  <div key={a.approval_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <div style={{ fontSize: 13 }}>
                      <strong>{a.agent_id}</strong> ({a.task_id}): {a.details}
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <button className="success" onClick={() => decideApproval(a.approval_id, true)}>Approve</button>
                      <button className="danger" onClick={() => decideApproval(a.approval_id, false)}>Reject</button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div className="card">
              <h2>
                Execution DAG {detail.dag ? `(v${detail.dag.version} — ${detail.dag.tasks.length} tasks)` : ''}
              </h2>
              {detail.parallel_layers.length === 0 ? (
                <div style={{ color: '#94a3b8', fontSize: 13 }}>Planning DAG...</div>
              ) : (
                <div className="dag-layers">
                  {detail.parallel_layers.map((layer, idx) => (
                    <div key={idx} className="dag-layer">
                      <div style={{ fontSize: 11, color: '#7dd3fc', fontWeight: 700 }}>
                        Stage {idx + 1} ({layer.length > 1 ? 'Parallel' : 'Sequential'})
                      </div>
                      {layer.map((tid) => {
                        const task = taskById.get(tid);
                        if (!task) return null;
                        return (
                          <div key={tid} className="dag-node">
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                              <div className="dag-node-title">{task.name}</div>
                              <span className={`badge status-${task.status}`}>{task.status}</span>
                            </div>
                            <div className="dag-node-meta">
                              ID: {task.task_id} · Agent: {task.assigned_agent_id || 'unassigned'}
                            </div>
                            {task.dependencies.length > 0 && (
                              <div className="dag-node-meta">Deps: {task.dependencies.join(', ')}</div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="grid-2">
              <div className="card">
                <h3>Dynamically Generated Subagents ({detail.agents.length})</h3>
                {detail.agents.map((ag) => (
                  <div key={ag.agent_id} className="dag-node" style={{ marginBottom: 8 }}>
                    <div className="dag-node-title">{ag.name} ({ag.agent_id})</div>
                    <div className="dag-node-meta">Role: {ag.role}</div>
                    <div className="dag-node-meta">Model: {ag.model_config_spec?.litellm_model}</div>
                    <div className="dag-node-meta">Tools: {ag.allowed_tools.join(', ')}</div>
                  </div>
                ))}
              </div>

              <div className="card">
                <h3>Live Execution Trace ({detail.events.length})</h3>
                <div className="logs">
                  {detail.events.map((ev) => (
                    <div key={ev.event_id} className="log-line">
                      <span className="log-time">{new Date(ev.timestamp).toLocaleTimeString()}</span>
                      <span className="log-type">[{ev.event_type}]</span>
                      {ev.task_id ? <strong>({ev.task_id}) </strong> : null}
                      <span>{ev.message}</span>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {detail.report && (
              <div className="card">
                <h3>Final Delivery KPIs (BRD Section 12)</h3>
                <div className="kpi-grid">
                  <div className="kpi-box">
                    <div className="kpi-label">Task Completion</div>
                    <div className="kpi-val">{((detail.report.kpis.task_completion_rate || 0) * 100).toFixed(0)}%</div>
                  </div>
                  <div className="kpi-box">
                    <div className="kpi-label">DAG Validity</div>
                    <div className="kpi-val">{((detail.report.kpis.dag_validity_rate || 0) * 100).toFixed(0)}%</div>
                  </div>
                  <div className="kpi-box">
                    <div className="kpi-label">Integration Rate</div>
                    <div className="kpi-val">{((detail.report.kpis.integration_success_rate || 0) * 100).toFixed(0)}%</div>
                  </div>
                  <div className="kpi-box">
                    <div className="kpi-label">Parallel Speedup</div>
                    <div className="kpi-val">{(detail.report.kpis.parallelization_speedup || 1).toFixed(2)}x</div>
                  </div>
                  <div className="kpi-box">
                    <div className="kpi-label">Total Tokens</div>
                    <div className="kpi-val">
                      {((detail.report.kpis.total_prompt_tokens || 0) + (detail.report.kpis.total_completion_tokens || 0)).toLocaleString()}
                    </div>
                  </div>
                  <div className="kpi-box">
                    <div className="kpi-label">Wall Time</div>
                    <div className="kpi-val">{(detail.report.kpis.total_wall_time_seconds || 0).toFixed(1)}s</div>
                  </div>
                </div>
              </div>
            )}

            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                <h3 style={{ margin: 0 }}>Generated Workspace Files ({files.length})</h3>
                <a
                  href={`/api/runs/${detail.run.run_id}/download`}
                  style={{
                    background: '#16a34a',
                    color: '#fff',
                    padding: '6px 12px',
                    borderRadius: 8,
                    fontSize: 12,
                    fontWeight: 600,
                    textDecoration: 'none',
                  }}
                >
                  Download ZIP
                </a>
              </div>
              {files.length === 0 ? (
                <div style={{ color: '#94a3b8', fontSize: 13 }}>No files generated yet.</div>
              ) : (
                <div className="grid-2">
                  <div className="logs" style={{ maxHeight: 260 }}>
                    {files.map((f) => (
                      <div
                        key={f.path}
                        onClick={() => openFile(detail.run.run_id, f.path)}
                        style={{
                          padding: '5px 8px',
                          borderRadius: 6,
                          cursor: 'pointer',
                          background: selectedFile === f.path ? '#1e293b' : 'transparent',
                          display: 'flex',
                          justifyContent: 'space-between',
                        }}
                      >
                        <span>{f.path}</span>
                        <span style={{ color: '#64748b' }}>{f.size_bytes} B</span>
                      </div>
                    ))}
                  </div>
                  <pre
                    className="logs"
                    style={{
                      margin: 0,
                      maxHeight: 260,
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                    }}
                  >
                    {selectedFile ? fileContent : 'Click a file on the left to inspect its generated code.'}
                  </pre>
                </div>
              )}
            </div>
          </>
        )}
      </main>
    </div>
  );
}
