import { useEffect, useRef, useState } from "react";
import type { DragEvent, FormEvent } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  API_BASE_URL,
  ApiError,
  FRAMEWORKS,
  createProject,
  getProject,
  getRun,
  listProjects,
  deleteProject,
  updateFramework,
  updateMappingAllocations,
  updateProject,
  uploadMergedRun,
  uploadRun,
} from "./api";
import type { ExportTarget, Framework, MappingAllocationInput, Project, RunSnapshot } from "./api";
import { ExportStudioModal } from "./ExportStudioModal";
import type { ExportCompletionSummary } from "./ExportStudioModal";
import { OcrErrorBoundary } from "./components/OcrPanelExtras";
import { OcrReviewWorkbench } from "./components/OcrReviewWorkbench";
import { GlassSegmentedControl } from "./GlassSegmentedControl";
import { GlassSelect } from "./GlassSelect";
import { LIQUID_SPRING, MICRO_TRANSITION, TAP_SCALE } from "./motion";
import { ProjectActionsMenu } from "./ProjectActionsMenu";
import {
  AuditDrawer,
  ChecksView,
  MappingView,
  RatiosView,
  StatementsView,
  selectedRunSummary,
} from "./WorkspaceViews";
import type { AuditSelection, WorkspaceTab } from "./WorkspaceViews";
import { frameworkLabel, shortDate } from "./format";

interface SavedRunRef {
  id: string;
  source_filename: string;
  created_at: string;
}

const RUN_STORAGE_KEY = "balanciv.saved-run-ids.v1";
const WORKSPACE_TABS: WorkspaceTab[] = ["Statements", "Ratios", "Checks & Exceptions", "Ledger Mapping"];
const PROCESSING_STEPS = [
  "Ingesting ledger files",
  "Validating trial balance",
  "Mapping accounts",
  "Generating statements & ratios",
];

interface UploadProgress {
  current: number;
  total: number;
  fileName: string;
  stepIndex: number;
}

interface UploadCompletion {
  files: string[];
  periods: string[];
  passed: boolean;
  exceptionCount: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function readSavedRuns(): Record<string, SavedRunRef[]> {
  try {
    const rawValue = window.localStorage.getItem(RUN_STORAGE_KEY);
    if (rawValue === null) return {};
    const parsed: unknown = JSON.parse(rawValue);
    if (!isRecord(parsed)) return {};
    const result: Record<string, SavedRunRef[]> = {};
    for (const [projectId, refs] of Object.entries(parsed)) {
      if (!Array.isArray(refs)) continue;
      result[projectId] = refs.flatMap((ref): SavedRunRef[] => {
        if (!isRecord(ref) || typeof ref.id !== "string" || typeof ref.source_filename !== "string" || typeof ref.created_at !== "string") return [];
        return [{ id: ref.id, source_filename: ref.source_filename, created_at: ref.created_at }];
      });
    }
    return result;
  } catch {
    return {};
  }
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return `${error.message} (${error.status})`;
  if (error instanceof Error) return error.message;
  return "An unexpected error occurred while contacting the Balanciv API.";
}

function displayFramework(framework: Framework): string {
  return frameworkLabel(framework);
}

function FrameworkSelect({
  value,
  disabled,
  onChange,
}: {
  value: Framework;
  disabled?: boolean;
  onChange: (framework: Framework) => void;
}) {
  return (
    <GlassSelect
      ariaLabel="Accounting framework"
      className="framework-select"
      disabled={disabled}
      onChange={(framework) => onChange(framework as Framework)}
      options={FRAMEWORKS.map((framework) => ({ value: framework, label: displayFramework(framework) }))}
      value={value}
    />
  );
}

function ProjectDialog({
  busy,
  onClose,
  onCreate,
}: {
  busy: boolean;
  onClose: () => void;
  onCreate: (input: { name: string; entity_name: string; default_framework: Framework }) => void;
}) {
  const [name, setName] = useState("");
  const [entityName, setEntityName] = useState("");
  const [framework, setFramework] = useState<Framework>("IND_AS_SCH_III");
  const [formError, setFormError] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (name.trim().length === 0 || entityName.trim().length === 0) {
      setFormError("Enter a project name and entity name to continue.");
      return;
    }
    setFormError("");
    onCreate({ name: name.trim(), entity_name: entityName.trim(), default_framework: framework });
  }

  return (
    <motion.div className="modal-backdrop" onClick={onClose} role="presentation" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
      <motion.section aria-labelledby="new-project-title" aria-modal="true" className="glass-panel project-modal" onClick={(event) => event.stopPropagation()} role="dialog" initial={{ opacity: 0, scale: 0.94, y: 14 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.97, y: 8 }} transition={LIQUID_SPRING}>
        <div className="modal-heading"><div><p className="eyebrow">Workspace setup</p><h2 id="new-project-title">Create a project</h2></div><motion.button aria-label="Close dialog" className="icon-button" onClick={onClose} type="button" whileTap={TAP_SCALE}>×</motion.button></div>
        <form className="project-form" onSubmit={submit}>
          <label>Project name<input autoFocus maxLength={200} onChange={(event) => setName(event.currentTarget.value)} placeholder="FY26 monthly close" value={name} /></label>
          <label>Entity name<input maxLength={200} onChange={(event) => setEntityName(event.currentTarget.value)} placeholder="Your company or entity" value={entityName} /></label>
          <label>Default framework<FrameworkSelect onChange={setFramework} value={framework} /></label>
          {formError && <p className="form-error" role="alert">{formError}</p>}
          <motion.button className="glass-button primary-button modal-submit" disabled={busy} type="submit" whileTap={TAP_SCALE}>{busy ? <><span className="button-spinner" /> Creating…</> : "Create project"}</motion.button>
        </form>
      </motion.section>
    </motion.div>
  );
}

function EditProjectDialog({
  busy,
  onClose,
  onSave,
  project,
}: {
  busy: boolean;
  onClose: () => void;
  onSave: (input: { name: string; entity_name: string; default_framework: Framework }) => void;
  project: Project;
}) {
  const [name, setName] = useState(project.name);
  const [entityName, setEntityName] = useState(project.entity_name);
  const [framework, setFramework] = useState<Framework>(project.default_framework);
  const [formError, setFormError] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (name.trim().length === 0 || entityName.trim().length === 0) {
      setFormError("Add a project name and entity name to save these details.");
      return;
    }
    setFormError("");
    onSave({ name: name.trim(), entity_name: entityName.trim(), default_framework: framework });
  }

  return (
    <motion.div className="modal-backdrop" onClick={onClose} role="presentation" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
      <motion.section
        aria-labelledby="edit-project-title"
        aria-modal="true"
        className="glass-panel project-modal"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        initial={{ opacity: 0, scale: 0.94, y: 14 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.97, y: 8 }}
        transition={LIQUID_SPRING}
      >
        <div className="modal-heading"><div><p className="eyebrow">Project settings</p><h2 id="edit-project-title">Edit project</h2></div><motion.button aria-label="Close dialog" className="icon-button" onClick={onClose} type="button" whileTap={TAP_SCALE}>×</motion.button></div>
        <form className="project-form" onSubmit={submit}>
          <label>Project name<input autoFocus maxLength={200} onChange={(event) => setName(event.currentTarget.value)} value={name} /></label>
          <label>Entity name<input maxLength={200} onChange={(event) => setEntityName(event.currentTarget.value)} value={entityName} /></label>
          <label>Default framework<FrameworkSelect onChange={setFramework} value={framework} /></label>
          {formError && <p className="form-error" role="alert">{formError}</p>}
          <div className="modal-actions"><motion.button className="glass-button" disabled={busy} onClick={onClose} type="button" whileTap={TAP_SCALE}>Cancel</motion.button><motion.button className="glass-button primary-button" disabled={busy} type="submit" whileTap={TAP_SCALE}>{busy ? <><span className="button-spinner" /> Saving…</> : "Save changes"}</motion.button></div>
        </form>
      </motion.section>
    </motion.div>
  );
}

function DeleteProjectDialog({
  busy,
  onClose,
  onConfirm,
  project,
}: {
  busy: boolean;
  onClose: () => void;
  onConfirm: () => void;
  project: Project;
}) {
  return (
    <motion.div className="modal-backdrop" onClick={onClose} role="presentation" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
      <motion.section
        aria-labelledby="delete-project-title"
        aria-modal="true"
        className="glass-panel project-modal delete-modal"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        initial={{ opacity: 0, scale: 0.94, y: 14 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.97, y: 8 }}
        transition={LIQUID_SPRING}
      >
        <div className="modal-heading"><div><p className="eyebrow">Permanent action</p><h2 id="delete-project-title">Delete project?</h2></div><motion.button aria-label="Close dialog" className="icon-button" onClick={onClose} type="button" whileTap={TAP_SCALE}>×</motion.button></div>
        <p className="delete-copy"><strong>{project.name}</strong> and its saved runs and mapping overrides will be permanently removed.</p>
        <div className="modal-actions"><motion.button className="glass-button" disabled={busy} onClick={onClose} type="button" whileTap={TAP_SCALE}>Cancel</motion.button><motion.button className="glass-button destructive-button" disabled={busy} onClick={onConfirm} type="button" whileTap={TAP_SCALE}>{busy ? <><span className="button-spinner" /> Removing…</> : "Confirm delete"}</motion.button></div>
      </motion.section>
    </motion.div>
  );
}

function UploadCard({
  project,
  busy,
  onUpload,
}: {
  project: Project;
  busy: boolean;
  onUpload: (files: File[], framework: Framework, merge: boolean) => void;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [framework, setFramework] = useState<Framework>(project.default_framework);
  const [uploadMode, setUploadMode] = useState<"merge" | "separate">("merge");
  const [dragging, setDragging] = useState(false);
  const [fileError, setFileError] = useState("");

  useEffect(() => {
    setFramework(project.default_framework);
    setFiles([]);
    setUploadMode("merge");
  }, [project.id, project.default_framework]);

  function acceptFiles(candidates: File[]) {
    if (candidates.length === 0) return;
    const accepted = candidates.filter((candidate) => /\.(csv|tsv|xlsx|xls|xml|xbrl|xhtml|pdf)$/i.test(candidate.name));
    setFiles(accepted);
    setFileError(accepted.length === candidates.length ? "" : "Some files were skipped. Choose .csv, .tsv, .xlsx, .xls, .xml, .xbrl, .xhtml, or .pdf files.");
  }

  function handleDrop(event: DragEvent<HTMLElement>) {
    event.preventDefault();
    setDragging(false);
    acceptFiles(Array.from(event.dataTransfer.files));
  }

  const isMergeMode = files.length >= 2 && uploadMode === "merge";

  return (
    <section className="upload-stage">
      <div className="upload-intro"><span className="upload-orbit" aria-hidden="true"><span>↥</span></span><p className="eyebrow">Start with a trial balance</p><h2>Bring your numbers into focus.</h2><p>Drop one or more files to build linked statements, ratios, checks, and a traceable audit view.</p></div>
      <div className={dragging ? "glass-panel upload-card dragging" : "glass-panel upload-card"} onDragEnter={(event) => { event.preventDefault(); setDragging(true); }} onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }} onDragOver={(event) => event.preventDefault()} onDrop={handleDrop}>
        <div className="upload-card-top"><div><span className="eyebrow">Financial source file</span><h3>Upload source file</h3></div><span className="file-types">CSV · TSV · XLSX · XLS · XML · XBRL · PDF</span></div>
        <motion.button className="dropzone" onClick={() => fileInput.current?.click()} type="button" whileTap={TAP_SCALE}>
          <span className="dropzone-icon" aria-hidden="true">⇧</span>
          <strong>{files.length === 1 ? files[0]?.name : files.length > 1 ? `${files.length} files ready` : "Choose files or drop them here"}</strong>
          <span>{files.length > 0 ? files.map((file) => file.name).join(" · ") : "CSV, TSV, Excel, Tally XML, XBRL, or digital PDF · multiple files supported"}</span>
        </motion.button>
        <input accept=".csv,.tsv,.xlsx,.xls,.xml,.xbrl,.xhtml,.pdf" className="visually-hidden" multiple onChange={(event) => acceptFiles(Array.from(event.currentTarget.files ?? []))} ref={fileInput} type="file" />
        {fileError && <p className="form-error" role="alert">{fileError}</p>}
        {files.length >= 2 && (
          <div className="upload-mode-field">
            <span className="upload-mode-label">Multi-file mode</span>
            <GlassSegmentedControl<"merge" | "separate">
              ariaLabel="Multi-file upload mode"
              className="upload-mode-control"
              onChange={setUploadMode}
              options={[
                { value: "merge", label: "Merge into one report" },
                { value: "separate", label: "Create separate runs" },
              ]}
              role="radiogroup"
              size="sm"
              value={uploadMode}
            />
          </div>
        )}
        <label className="framework-field">Reporting framework<FrameworkSelect disabled={busy} onChange={setFramework} value={framework} /></label>
        <motion.button className="glass-button primary-button upload-submit" disabled={busy || files.length === 0} onClick={() => onUpload(files, framework, isMergeMode)} type="button" whileTap={TAP_SCALE}>
          {busy ? <><span className="button-spinner" /> Processing with Balanciv engine…</> : <><span aria-hidden="true">↗</span> {isMergeMode ? "Merge & analyze" : "Upload & analyze"}</>}
        </motion.button>
        <p className="upload-footnote"><span className="secure-dot" /> Files are processed by your local Balanciv API.</p>
      </div>
    </section>
  );
}

export default function App() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [activeRun, setActiveRun] = useState<RunSnapshot | null>(null);
  const [savedRuns, setSavedRuns] = useState<Record<string, SavedRunRef[]>>(() => readSavedRuns());
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("Statements");
  const [mappingUnmappedOnly, setMappingUnmappedOnly] = useState(false);
  const [showFailedChecksOnly, setShowFailedChecksOnly] = useState(false);
  const [failedCheckFocusTrigger, setFailedCheckFocusTrigger] = useState(0);
  const [auditSelection, setAuditSelection] = useState<AuditSelection | null>(null);
  const [error, setError] = useState("");
  const [isBooting, setIsBooting] = useState(true);
  const [isSelectingProject, setIsSelectingProject] = useState(false);
  const [isCreatingProject, setIsCreatingProject] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [isRecomputing, setIsRecomputing] = useState(false);
  const [exportStudioTarget, setExportStudioTarget] = useState<ExportTarget | null>(null);
  const [exportCompletion, setExportCompletion] = useState<ExportCompletionSummary | null>(null);
  const [showProjectDialog, setShowProjectDialog] = useState(false);
  const [editingProject, setEditingProject] = useState<Project | null>(null);
  const [deletingProject, setDeletingProject] = useState<Project | null>(null);
  const [openMenuProjectId, setOpenMenuProjectId] = useState<string | null>(null);
  const [isSavingProject, setIsSavingProject] = useState(false);
  const [isDeletingProject, setIsDeletingProject] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<UploadProgress | null>(null);
  const [uploadCompletion, setUploadCompletion] = useState<UploadCompletion | null>(null);
  const [showOcrWorkbench, setShowOcrWorkbench] = useState(false);

  const ocrBlocked = Boolean(
    activeRun?.run.ocr_export_blocked ||
      (activeRun?.run.ocr_open_flag_count ?? 0) > 0 ||
      (activeRun?.run.ocr_v0_count ?? 0) > 0,
  );

  useEffect(() => {
    if (!uploadCompletion) return undefined;
    const timeout = window.setTimeout(() => setUploadCompletion(null), 9000);
  return () => window.clearTimeout(timeout);
  }, [uploadCompletion]);

  useEffect(() => {
    if (!exportCompletion) return undefined;
    const timeout = window.setTimeout(() => setExportCompletion(null), 8000);
  return () => window.clearTimeout(timeout);
  }, [exportCompletion]);

  useEffect(() => {
    let alive = true;
    async function bootstrap() {
      try {
        const projectResponse = await listProjects();
        if (!alive) return;
        setProjects(projectResponse.projects);
        const firstProject = projectResponse.projects[0];
        if (firstProject) {
          const project = await getProject(firstProject.id);
          if (!alive) return;
          setSelectedProject(project);
          const savedRun = savedRuns[project.id]?.[0];
          if (savedRun) {
            const run = await getRun(savedRun.id);
            if (alive && run.run.project_id === project.id) setActiveRun(run);
          }
        }
      } catch (loadError) {
        if (alive) setError(errorMessage(loadError));
      } finally {
        if (alive) setIsBooting(false);
      }
    }
    void bootstrap();
  return () => { alive = false; };
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(RUN_STORAGE_KEY, JSON.stringify(savedRuns));
    } catch {
      setError("The browser could not store saved run references locally.");
    }
  }, [savedRuns]);

  function rememberRun(run: RunSnapshot) {
    setSavedRuns((current) => {
      const existing = current[run.run.project_id] ?? [];
      const updatedForProject = [
        { id: run.run.id, source_filename: run.run.source_filename, created_at: run.run.created_at },
        ...existing.filter((savedRun) => savedRun.id !== run.run.id),
      ];
      const updated = { ...current, [run.run.project_id]: updatedForProject };
      return updated;
    });
  }

  async function selectProject(projectSummary: Project) {
    setError("");
    setIsSelectingProject(true);
    setActiveRun(null);
    setAuditSelection(null);
    setShowFailedChecksOnly(false);
    try {
      const project = await getProject(projectSummary.id);
      setSelectedProject(project);
      const mostRecent = savedRuns[project.id]?.[0];
      if (mostRecent) {
        const run = await getRun(mostRecent.id);
        if (run.run.project_id === project.id) setActiveRun(run);
      }
    } catch (loadError) {
      setError(errorMessage(loadError));
    } finally {
      setIsSelectingProject(false);
    }
  }

  async function selectSavedRun(runReference: SavedRunRef) {
    setError("");
    setIsSelectingProject(true);
    try {
      const run = await getRun(runReference.id);
      if (selectedProject && run.run.project_id !== selectedProject.id) {
        throw new Error("This saved run belongs to a different project.");
      }
      setActiveRun(run);
      setAuditSelection(null);
      setShowFailedChecksOnly(false);
    } catch (loadError) {
      setError(errorMessage(loadError));
    } finally {
      setIsSelectingProject(false);
    }
  }

  async function handleCreateProject(input: { name: string; entity_name: string; default_framework: Framework }) {
    setIsCreatingProject(true);
    setError("");
    try {
      const project = await createProject(input);
      setProjects((current) => [...current, project]);
      setSelectedProject(project);
      setActiveRun(null);
      setShowFailedChecksOnly(false);
      setShowProjectDialog(false);
    } catch (createError) {
      setError(errorMessage(createError));
    } finally {
      setIsCreatingProject(false);
    }
  }

  async function handleEditProject(input: { name: string; entity_name: string; default_framework: Framework }) {
    if (!editingProject) return;
    setIsSavingProject(true);
    setError("");
    try {
      const updated = await updateProject(editingProject.id, input);
      setProjects((current) => current.map((project) => project.id === updated.id ? updated : project));
      setSelectedProject((current) => current?.id === updated.id ? updated : current);
      setEditingProject(null);
    } catch (updateError) {
      setError(errorMessage(updateError));
    } finally {
      setIsSavingProject(false);
    }
  }

  async function handleDeleteProject() {
    if (!deletingProject) return;
    const projectId = deletingProject.id;
    setIsDeletingProject(true);
    setError("");
    try {
      await deleteProject(projectId);
      setProjects((current) => current.filter((project) => project.id !== projectId));
      setSavedRuns((current) => {
        const updated = { ...current };
        delete updated[projectId];
        return updated;
      });
      if (selectedProject?.id === projectId) {
        setSelectedProject(null);
        setActiveRun(null);
        setAuditSelection(null);
        setShowFailedChecksOnly(false);
      }
      setDeletingProject(null);
    } catch (deleteError) {
      setError(errorMessage(deleteError));
    } finally {
      setIsDeletingProject(false);
    }
  }

  async function handleUpload(files: File[], framework: Framework, merge: boolean) {
    if (!selectedProject) return;
    setIsUploading(true);
    setError("");
    setUploadCompletion(null);
    const completedRuns: RunSnapshot[] = [];
    const failures: string[] = [];
    if (merge && files.length >= 2) {
      setUploadProgress({
        current: 1,
        total: 1,
        fileName: `${files.length} files (${files.map((file) => file.name).join(" · ")})`,
        stepIndex: 0,
      });
      const timer = window.setInterval(() => {
        setUploadProgress((current) => current === null ? null : {
          ...current,
          stepIndex: Math.min(current.stepIndex + 1, PROCESSING_STEPS.length - 1),
        });
      }, 900);
      try {
        completedRuns.push(await uploadMergedRun(selectedProject.id, files, framework));
      } catch (uploadError) {
        failures.push(errorMessage(uploadError));
      } finally {
        window.clearInterval(timer);
      }
    } else {
      for (const [index, file] of files.entries()) {
        setUploadProgress({ current: index + 1, total: files.length, fileName: file.name, stepIndex: 0 });
        const timer = window.setInterval(() => {
          setUploadProgress((current) => current === null ? null : {
            ...current,
            stepIndex: Math.min(current.stepIndex + 1, PROCESSING_STEPS.length - 1),
          });
        }, 900);
        try {
          completedRuns.push(await uploadRun(selectedProject.id, file, framework));
        } catch (uploadError) {
          failures.push(`${file.name}: ${errorMessage(uploadError)}`);
        } finally {
          window.clearInterval(timer);
        }
      }
    }
    setUploadProgress(null);
    if (completedRuns.length > 0) {
      const latestRun = completedRuns[completedRuns.length - 1];
      if (latestRun) {
        setActiveRun(latestRun);
        setActiveTab("Statements");
        setAuditSelection(null);
      }
      completedRuns.forEach((run) => rememberRun(run));
      const summaries = completedRuns.map((run) => selectedRunSummary(run));
      const periods = [...new Set(completedRuns.flatMap((run) => run.statements.map((statement) => statement.period)))].sort();
      const sourceFiles = completedRuns.flatMap((run) =>
        run.run.source_filenames && run.run.source_filenames.length > 0
          ? run.run.source_filenames
          : [run.run.source_filename],
      );
      setUploadCompletion({
        files: sourceFiles,
        periods,
        passed: summaries.every((summary) => summary.passed),
        exceptionCount: summaries.reduce((count, summary) => count + summary.exceptionCount, 0),
      });
    }
    if (failures.length > 0) {
      setError(failures.join(" · "));
    } else if (completedRuns.length === 0) {
      setError("No files were processed.");
    }
    setIsUploading(false);
  }

  async function handleFrameworkChange(framework: Framework) {
    if (!activeRun || framework === activeRun.framework) return;
    setIsRecomputing(true);
    setError("");
    try {
      const updatedRun = await updateFramework(activeRun.run.id, framework);
      setActiveRun(updatedRun);
      rememberRun(updatedRun);
    } catch (frameworkError) {
      setError(errorMessage(frameworkError));
    } finally {
      setIsRecomputing(false);
    }
  }

  async function handleMappingSave(allocations: Record<string, MappingAllocationInput[]>) {
    if (!activeRun || Object.keys(allocations).length === 0) return;
    setIsRecomputing(true);
    setError("");
    try {
      const updatedRun = await updateMappingAllocations(activeRun.run.id, allocations);
      setActiveRun(updatedRun);
      rememberRun(updatedRun);
    } catch (mappingError) {
      setError(errorMessage(mappingError));
    } finally {
      setIsRecomputing(false);
    }
  }

  const runSummary = activeRun ? selectedRunSummary(activeRun) : null;
  const projectRuns = selectedProject ? savedRuns[selectedProject.id] ?? [] : [];

  const unmappedCount = activeRun
    ? Math.max(
        activeRun.mappings.filter((item) => item.status === "UNMAPPED").length,
        activeRun.unmapped_items.length,
      )
    : 0;

  useEffect(() => {
    setMappingUnmappedOnly(false);
    setShowOcrWorkbench(false);
  }, [activeRun?.run.id, selectedProject?.id]);

  return (
    <div className="app-shell">
      <div className="ambient ambient-upper" aria-hidden="true" />
      <div className="ambient ambient-lower" aria-hidden="true" />
      <aside className="sidebar glass-panel">
        <div className="brand-lockup"><div className="brand-mark"><span>B</span><i /></div><span className="brand-name">balanciv</span><span className="brand-local">LOCAL</span></div>
        <div className="sidebar-divider" />
        <div className="sidebar-section-heading"><span>Projects</span><motion.button aria-label="Create project" className="icon-button add-project-button" onClick={() => setShowProjectDialog(true)} type="button" whileTap={TAP_SCALE}>+</motion.button></div>
        <motion.button className="sidebar-create-button" onClick={() => setShowProjectDialog(true)} type="button" whileTap={TAP_SCALE}><span className="create-plus">+</span> New project</motion.button>
        <div className="project-list" aria-label="Projects">
          {isBooting ? <div className="sidebar-loading"><span className="button-spinner" /> Loading projects</div> : projects.length === 0 ? <p className="sidebar-empty">Your projects will appear here.</p> : projects.map((project) => {
            const isSelected = selectedProject?.id === project.id;
            const isMenuOpen = openMenuProjectId === project.id;
  return (
              <div
                className={`project-nav-shell${isSelected ? " selected" : ""}${isMenuOpen ? " menu-open" : ""}`}
                key={project.id}
              >
                <motion.button className="project-nav-item" onClick={() => { setOpenMenuProjectId(null); void selectProject(project); }} type="button" whileTap={TAP_SCALE}>
                  <span className="project-avatar">{project.name.slice(0, 1).toLocaleUpperCase()}</span>
                  <span className="project-nav-copy"><strong>{project.name}</strong><small>{project.entity_name}</small></span>
                  {isSelected && <span className="selected-indicator" />}
                </motion.button>
                <ProjectActionsMenu
                  isOpen={isMenuOpen}
                  onClose={() => setOpenMenuProjectId((current) => (current === project.id ? null : current))}
                  onDelete={() => setDeletingProject(project)}
                  onEdit={() => setEditingProject(project)}
                  onToggle={() => setOpenMenuProjectId((current) => (current === project.id ? null : project.id))}
                  projectName={project.name}
                />
              </div>
            );
          })}
        </div>
        {selectedProject && <div className="sidebar-runs">
          <div className="sidebar-section-heading runs-heading"><span>Recent runs</span><span className="run-count">{projectRuns.length}</span></div>
          {projectRuns.length === 0 ? <p className="sidebar-empty run-empty">No saved runs yet.</p> : projectRuns.map((run) => (
            <motion.button className={activeRun?.run.id === run.id ? "run-nav-item selected" : "run-nav-item"} key={run.id} onClick={() => { void selectSavedRun(run); }} type="button" whileTap={TAP_SCALE}>
              <span className="run-file-icon">↳</span><span className="run-nav-copy"><strong>{run.source_filename}</strong><small>{shortDate(run.created_at)}</small></span>
            </motion.button>
          ))}
        </div>}
        <div className="sidebar-spacer" />
        <div className="local-status"><span className="secure-dot" /><span><strong>Local workspace</strong><small>SQLite · API connected on demand</small></span></div>
        <div className="sidebar-footer"><span className="brand-footer-mark">◈</span><span>Balanciv Workspace</span><span className="version-label">PHASE 1</span></div>
      </aside>

      <main className="main-area">
        <div className="main-topline"><div className="breadcrumb"><span>Workspace</span><span className="breadcrumb-separator">/</span><strong>{selectedProject?.name ?? "Overview"}</strong></div><div className="topline-status"><span className="connection-dot" />On-device processing</div></div>
        {error && <div className="error-banner" role="alert"><span className="error-mark">!</span><div><strong>Request needs attention</strong><p>{error}</p></div><motion.button aria-label="Dismiss error" className="icon-button error-dismiss" onClick={() => setError("")} type="button" whileTap={TAP_SCALE}>×</motion.button></div>}

        <AnimatePresence mode="wait" initial={false}>
        <motion.div
          className="main-screen"
          key={!selectedProject ? "welcome" : activeRun ? `${selectedProject.id}:${activeRun.run.id}` : `${selectedProject.id}:upload`}
          initial={{ opacity: 0, y: 9, filter: "blur(5px)" }}
          animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
          exit={{ opacity: 0, y: -6, filter: "blur(4px)" }}
          transition={MICRO_TRANSITION}
        >
        {!selectedProject ? (
          <section className="welcome-state">
            <div className="welcome-glass"><div className="welcome-mark">B</div><p className="eyebrow">Obsidian workspace</p><h1>Your financials,<br /><span>clear and connected.</span></h1><p>Start with a project to turn a trial balance into linked statements, exact ratios, and traceable checks.</p><motion.button className="glass-button primary-button" onClick={() => setShowProjectDialog(true)} type="button" whileTap={TAP_SCALE}>Create your first project <span aria-hidden="true">↗</span></motion.button></div>
          </section>
        ) : isBooting || isSelectingProject ? (
          <div className="workspace-loading glass-panel"><span className="button-spinner" /><div><strong>Opening workspace</strong><span>Loading project and saved run data…</span></div></div>
        ) : !activeRun ? (
          <UploadCard busy={isUploading} onUpload={(files, framework, merge) => { void handleUpload(files, framework, merge); }} project={selectedProject} />
        ) : (
          <div className="workspace-content">
            <section className="floating-run-header glass-panel">
              <div className="run-identity"><div className="file-symbol">▤</div><div className="run-identity-copy"><span className="eyebrow">{selectedProject.entity_name}</span><h1>{activeRun.run.source_filename}</h1><div className="run-meta-row"><span className="run-period-hint">{activeRun.statements.length > 0 ? `${new Set(activeRun.statements.map((statement) => statement.period)).size} reporting period${new Set(activeRun.statements.map((statement) => statement.period)).size === 1 ? "" : "s"}` : "Trial balance run"}{activeRun.run.source_filenames && activeRun.run.source_filenames.length > 1 ? ` · ${activeRun.run.source_filenames.length} files merged` : ""}</span><span className="run-mode-badge">{activeRun.run.document_mode === "PUBLISHED_STATEMENT" ? "Published Statement" : "Trial Balance"}{activeRun.run.source_format ? ` · ${activeRun.run.source_format.replace("_", " ")}` : ""}{activeRun.run.detected_scale && activeRun.run.detected_scale !== "UNITS" ? ` · ${activeRun.run.detected_scale_label ?? activeRun.run.detected_scale}` : ""}</span></div>{activeRun.run.source_filenames && activeRun.run.source_filenames.length > 1 && <span className="merged-files-meta">{activeRun.run.source_filenames.join(" · ")}</span>}</div></div>
              <div className="run-header-controls">
                {runSummary && (
                  <span
                    className={
                      runSummary.status === "INGESTION_FAILED"
                        ? "status-pill ingestion-failed overall-status"
                        : runSummary.passed
                          ? "status-pill pass overall-status"
                          : "status-pill fail overall-status"
                    }
                  >
                    <span className="status-indicator" />
                    {runSummary.status === "INGESTION_FAILED"
                      ? "INGESTION FAILED"
                      : runSummary.passed
                        ? "PASS"
                        : "FAIL"}
                    <span className="status-exception-count">{runSummary.exceptionCount} exceptions</span>
                  </span>
                )}
                <div className="framework-switcher"><span className="switcher-label">Framework</span><FrameworkSelect disabled={isRecomputing} onChange={(framework) => { void handleFrameworkChange(framework); }} value={activeRun.framework} /></div>
                <div className="export-trigger-group">
                  <motion.button className="glass-button export-button" disabled={runSummary?.status === "INGESTION_FAILED" || ocrBlocked} onClick={() => setExportStudioTarget("excel")} type="button" whileTap={TAP_SCALE}><span aria-hidden="true">↓</span> Export Excel</motion.button>
                  <motion.button className="glass-button export-button" disabled={runSummary?.status === "INGESTION_FAILED" || ocrBlocked} onClick={() => setExportStudioTarget("powerbi")} type="button" whileTap={TAP_SCALE}><span aria-hidden="true">◈</span> Power BI Pack</motion.button>
                </div>
              </div>
            </section>
            {activeRun.run.ocr_job_id && ocrBlocked && (
              <div className="ingestion-failed-banner ocr-gate-banner" role="alert">
                <span className="status-pill ingestion-failed">UNRESOLVED_AT_APPROVAL</span>
                <div className="ocr-gate-copy">
                  <strong>Exports locked — OCR verification required</strong>
                  <p>
                    {activeRun.run.ocr_open_flag_count ?? 0} open OCR flag
                    {(activeRun.run.ocr_open_flag_count ?? 0) === 1 ? "" : "s"} ·{" "}
                    {activeRun.run.ocr_v0_count ?? 0} unverified V0 cell
                    {(activeRun.run.ocr_v0_count ?? 0) === 1 ? "" : "s"} ·{" "}
                    {activeRun.run.ocr_v3_count ?? 0} arithmetically verified V3 cell
                    {(activeRun.run.ocr_v3_count ?? 0) === 1 ? "" : "s"}. Resolve flagged cells
                    before exporting.
                  </p>
                </div>
                <motion.button
                  className="glass-button primary-button ocr-open-workbench-btn"
                  onClick={() => setShowOcrWorkbench((prev) => !prev)}
                  type="button"
                  whileTap={TAP_SCALE}
                >
                  {showOcrWorkbench ? "Back to workspace" : "Open OCR Workbench"}
                </motion.button>
              </div>
            )}
            {showOcrWorkbench && activeRun.run.ocr_job_id && (
              <OcrErrorBoundary panelName="OCR Review Workbench">
                <OcrReviewWorkbench
                  apiBaseUrl={API_BASE_URL}
                  currentUser="reviewer"
                  jobId={activeRun.run.ocr_job_id}
                  onClose={() => {
                    setShowOcrWorkbench(false);
                    void getRun(activeRun.run.id)
                      .then((refreshed) => setActiveRun(refreshed))
                      .catch(() => {});
                  }}
                  pageNo={1}
                />
              </OcrErrorBoundary>
            )}
            {runSummary?.status === "INGESTION_FAILED" && (
              <div className="ingestion-failed-banner" role="alert">
                <span className="status-pill ingestion-failed">BLOCKED</span>
                <div>
                  <strong>Exports disabled — ingestion failed</strong>
                  <p>
                    {activeRun.audit_exceptions.find((exc) => exc.code === "INGESTION_FAILED")?.message ??
                      "Critical amount parse errors or zero non-zero numeric rows were detected. Review Checks & Exceptions for details."}
                  </p>
                </div>
              </div>
            )}

            <div className="workspace-tabs-wrap">
              <GlassSegmentedControl
                ariaLabel="Workspace views"
                className="workspace-tabs-track"
                onChange={setActiveTab}
                options={WORKSPACE_TABS.map((tab, index) => ({
                  value: tab,
                  label: (
                    <>
                      <span className="tab-index">0{index + 1}</span>
                      <span>{tab}</span>
                    </>
                  ),
                }))}
                role="tablist"
                size="lg"
                value={activeTab}
              />
              <span className="workspace-tab-caption">AUDITABLE FINANCIAL WORKSPACE</span>
            </div>
            <AnimatePresence mode="wait" initial={false}>
            <motion.div className="workspace-view" key={activeTab} initial={{ opacity: 0, y: 7, filter: "blur(4px)" }} animate={{ opacity: 1, y: 0, filter: "blur(0px)" }} exit={{ opacity: 0, y: -4, filter: "blur(3px)" }} transition={MICRO_TRANSITION}>
              {activeTab === "Statements" && (
                <StatementsView
                  onInspect={setAuditSelection}
                  onReviewUnmapped={() => {
                    setMappingUnmappedOnly(true);
                    setActiveTab("Ledger Mapping");
                  }}
                  statements={activeRun.statements}
                  unmappedCount={unmappedCount}
                />
              )}
              {activeTab === "Ratios" && <RatiosView ratios={activeRun.ratios} />}
              {activeTab === "Checks & Exceptions" && (
                <ChecksView
                  focusTrigger={failedCheckFocusTrigger}
                  onToggleFailedOnly={(next) => {
                    setShowFailedChecksOnly(next);
                    if (next) setFailedCheckFocusTrigger((current) => current + 1);
                  }}
                  run={activeRun}
                  showFailedOnly={showFailedChecksOnly}
                />
              )}
              {activeTab === "Ledger Mapping" && (
                <MappingView
                  mappings={activeRun.mappings}
                  onSave={(overrides) => {
                    void handleMappingSave(overrides);
                  }}
                  onToggleUnmappedOnly={setMappingUnmappedOnly}
                  saving={isRecomputing}
                  unmappedOnly={mappingUnmappedOnly}
                />
              )}
            </motion.div>
            </AnimatePresence>
          </div>
        )}
        </motion.div>
        </AnimatePresence>
      </main>
      <AuditDrawer onClose={() => setAuditSelection(null)} selection={auditSelection} />
      <AnimatePresence>{showProjectDialog && <ProjectDialog busy={isCreatingProject} onClose={() => setShowProjectDialog(false)} onCreate={(input) => { void handleCreateProject(input); }} />}</AnimatePresence>
      <AnimatePresence>{editingProject && <EditProjectDialog busy={isSavingProject} onClose={() => setEditingProject(null)} onSave={(input) => { void handleEditProject(input); }} project={editingProject} />}</AnimatePresence>
      <AnimatePresence>{deletingProject && <DeleteProjectDialog busy={isDeletingProject} onClose={() => setDeletingProject(null)} onConfirm={() => { void handleDeleteProject(); }} project={deletingProject} />}</AnimatePresence>
      <AnimatePresence>{exportStudioTarget && activeRun && selectedProject && <ExportStudioModal initialTarget={exportStudioTarget} onClose={() => setExportStudioTarget(null)} onComplete={(summary) => setExportCompletion(summary)} project={selectedProject} run={activeRun} />}</AnimatePresence>
      <AnimatePresence>{uploadProgress && <motion.div className="processing-backdrop" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
        <motion.section aria-live="polite" className="processing-panel glass-panel" initial={{ opacity: 0, scale: 0.94, y: 14 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.97, y: 8 }} transition={LIQUID_SPRING}>
          <div className="processing-ring"><motion.span animate={{ rotate: 360 }} transition={{ duration: 2.4, repeat: Infinity, ease: "linear" }} /></div>
          <p className="eyebrow">File {uploadProgress.current} of {uploadProgress.total}</p>
          <h2>Preparing your workspace</h2>
          <p className="processing-file">{uploadProgress.fileName}</p>
          <div className="processing-step-list">{PROCESSING_STEPS.map((step, index) => <div className={index === uploadProgress.stepIndex ? "processing-step current" : index < uploadProgress.stepIndex ? "processing-step complete" : "processing-step"} key={step}><span>{index < uploadProgress.stepIndex ? "✓" : index + 1}</span>{step}</div>)}</div>
          <div className="processing-track"><motion.span animate={{ width: `${((uploadProgress.current - 1 + (uploadProgress.stepIndex + 1) / PROCESSING_STEPS.length) / uploadProgress.total) * 100}%` }} transition={{ type: "spring", stiffness: 90, damping: 24 }} /></div>
        </motion.section>
      </motion.div>}</AnimatePresence>
      <AnimatePresence>{uploadCompletion && <motion.section aria-live="polite" className="completion-toast glass-panel" initial={{ opacity: 0, y: 16, scale: 0.96 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 12, scale: 0.97 }} transition={LIQUID_SPRING}>
        <motion.button aria-label="Dismiss upload summary" className="icon-button completion-close" onClick={() => setUploadCompletion(null)} type="button" whileTap={TAP_SCALE}>×</motion.button>
        <div className="completion-mark">✓</div><div className="completion-content"><p className="eyebrow">Processing complete</p><h2>{uploadCompletion.files.length} file{uploadCompletion.files.length === 1 ? "" : "s"} added</h2><p className="completion-files">{uploadCompletion.files.join(" · ")}</p><div className="completion-meta"><span>{uploadCompletion.periods.length > 0 ? uploadCompletion.periods.join(" · ") : "Periods unavailable"}</span><strong className={uploadCompletion.passed ? "completion-pass" : "completion-exception"}>{uploadCompletion.passed ? "PASS" : uploadCompletion.exceptionCount > 0 ? `${uploadCompletion.exceptionCount} exceptions` : "Checks need review"}</strong></div></div>
      </motion.section>}</AnimatePresence>
      <AnimatePresence>{exportCompletion && <motion.section aria-live="polite" className="completion-toast glass-panel" initial={{ opacity: 0, y: 16, scale: 0.96 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 12, scale: 0.97 }} transition={LIQUID_SPRING}>
        <motion.button aria-label="Dismiss export summary" className="icon-button completion-close" onClick={() => setExportCompletion(null)} type="button" whileTap={TAP_SCALE}>×</motion.button>
        <div className="completion-mark">✓</div><div className="completion-content"><p className="eyebrow">{exportCompletion.target === "excel" ? "Excel workbook ready" : exportCompletion.target === "powerbi" ? "Power BI pack ready" : "Combined bundle ready"}</p><h2>{exportCompletion.filename}</h2><p className="completion-files">{exportCompletion.detail}</p><div className="completion-meta"><span>{exportCompletion.periods.join(" · ")}</span><strong>{exportCompletion.frameworkLabel}</strong></div></div>
      </motion.section>}</AnimatePresence>
    </div>
  );
}
