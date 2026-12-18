import { Files, Plus, X } from 'lucide-react'
import { ChangeEvent, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ErrorNotice } from '../components/ErrorNotice'
import { GlassButton } from '../components/GlassButton'
import { GlassCard } from '../components/GlassCard'
import { ProcessingIndicator } from '../components/ProcessingIndicator'
import { ResultCard } from '../components/ResultCard'
import { ToolHeader } from '../components/ToolHeader'
import { useProcessing } from '../hooks/useProcessing'
import { ApiError, FileMeta, SpreadsheetFormat, deleteFile, inspectOrganize, uploadFile } from '../services/api'

type PdfAction = 'merge' | 'split' | 'extract'
type TableAction = 'table_merge' | 'table_sheets' | 'table_sheet_files' | 'table_split' | 'table_regions'
type Action = PdfAction | TableAction | 'zip'
type OutputFormat = SpreadsheetFormat

function parseRanges(text: string): [number, number][] | null {
  const chunks = text.split(',').map((part) => part.trim())
  if (!chunks.length || chunks.some((part) => !/^\d+\s*-\s*\d+$/.test(part))) return null
  return chunks.map((part) => part.split('-').map((value) => Number(value.trim())) as [number, number])
}

export default function OrganizePage() {
  const { t } = useTranslation()
  const input = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<FileMeta[]>([])
  const [action, setAction] = useState<Action>('zip')
  const [outputFormat, setOutputFormat] = useState<OutputFormat>('xlsx')
  const [pagesText, setPagesText] = useState('1')
  const [pagesPerFile, setPagesPerFile] = useState(1)
  const [rowRangesText, setRowRangesText] = useState('')
  const [hasHeader, setHasHeader] = useState(true)
  const [mergeAxis, setMergeAxis] = useState<'rows' | 'columns'>('rows')
  const [blankSeparator, setBlankSeparator] = useState(false)
  const [headerMismatch, setHeaderMismatch] = useState<{ filename: string; columns: string[] }[] | null>(null)
  const [inspecting, setInspecting] = useState(false)
  const [regionOutput, setRegionOutput] = useState<'sheets' | 'files'>('sheets')
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<ApiError | null>(null)
  const { state, run, reset } = useProcessing('organize')
  const allPdf = files.length > 0 && files.every((file) => file.format === 'pdf')
  const allTables = files.length > 0 && files.every((file) => file.kind === 'spreadsheet')
  const allowed = action === 'zip' ? files.length > 0
    : action === 'merge' ? files.length > 1 && allPdf
      : action === 'split' || action === 'extract' ? files.length === 1 && allPdf
        : action === 'table_merge' ? files.length > 1 && allTables
          : action === 'table_sheets' ? allTables
            : action === 'table_sheet_files' ? allTables
            : action === 'table_split' ? files.length === 1 && allTables
              : action === 'table_regions' ? allTables
              : false

  async function addFiles(event: ChangeEvent<HTMLInputElement>) {
    const selected = [...(event.target.files ?? [])]
    event.target.value = ''
    if (!selected.length || uploading) return
    if (files.length + selected.length > 50) {
      setUploadError(new ApiError('too_many_organize_files'))
      return
    }
    setUploading(true)
    setUploadError(null)
    const uploaded: FileMeta[] = []
    try {
      for (const file of selected) uploaded.push(await uploadFile(file))
      const nextFiles = [...files, ...uploaded]
      setFiles(nextFiles)
      if (nextFiles.every((file) => file.kind === 'spreadsheet')) {
        setAction(nextFiles.length > 1 ? 'table_merge' : 'table_sheets')
      } else if (nextFiles.every((file) => file.format === 'pdf')) {
        setAction('merge')
      } else {
        setAction('zip')
      }
      reset()
    } catch (error) {
      await Promise.all(uploaded.map((file) => deleteFile(file.id).catch(() => undefined)))
      setUploadError(error instanceof ApiError ? error : new ApiError('internal'))
    } finally {
      setUploading(false)
    }
  }

  function removeFile(id: string) {
    const remaining = files.filter((file) => file.id !== id)
    setFiles(remaining)
    void deleteFile(id).catch(() => undefined)
    if (remaining.length && remaining.every((file) => file.kind === 'spreadsheet')) setAction('table_sheets')
    else if (remaining.length && remaining.every((file) => file.format === 'pdf')) setAction('merge')
    else setAction('zip')
    reset()
  }

  async function start(confirmedMismatch = false) {
    const body: Record<string, unknown> = { action, file_ids: files.map((file) => file.id) }
    if (action === 'extract') {
      const pages = pagesText.split(',').map((text) => Number(text.trim()))
      if (!pages.length || pages.some((page) => !Number.isInteger(page) || page < 1)) {
        setUploadError(new ApiError('invalid_page_selection'))
        return
      }
      body.pages = pages
    }
    if (action === 'split') body.pages_per_file = pagesPerFile
    if (action.startsWith('table_')) {
      body.output_format = outputFormat
      body.has_header = hasHeader
    }
    if (action === 'table_merge') {
      body.merge_axis = mergeAxis
      body.blank_separator = blankSeparator
      body.allow_mismatched_headers = confirmedMismatch
      if (!confirmedMismatch && hasHeader) {
        setInspecting(true)
        try {
          const inspection = await inspectOrganize({ file_ids: files.map((file) => file.id), output_format: outputFormat, has_header: hasHeader })
          if (inspection.header_mismatch) {
            setHeaderMismatch(inspection.tables)
            setInspecting(false)
            return
          }
        } catch (error) {
          setUploadError(error instanceof ApiError ? error : new ApiError('internal'))
          setInspecting(false)
          return
        }
        setInspecting(false)
      }
    }
    if (action === 'table_split') {
      const ranges = parseRanges(rowRangesText)
      if (!ranges || ranges.some(([start, end]) => start < 1 || end < start)) {
        setUploadError(new ApiError('invalid_row_ranges'))
        return
      }
      body.row_ranges = ranges
    }
    if (action === 'table_regions') body.region_output = regionOutput
    setUploadError(null)
    setHeaderMismatch(null)
    void run('organize', body)
  }

  const header = <ToolHeader icon={<Files size={24} aria-hidden />} title={t('organize.title')} description={t('tools.organize')} />
  return <>
    {header}
    <div className="flex flex-col gap-5">
      {files.length === 0 ? (
        <GlassCard className="flex flex-col items-center gap-3 py-10 text-center">
          <Files size={32} aria-hidden />
          <p className="font-medium">{t('organize.pickFiles')}</p>
          <p className="hint">{t('organize.pickHint')}</p>
          <GlassButton variant="primary" icon={<Plus size={16} aria-hidden />} onClick={() => input.current?.click()} loading={uploading}>{t('organize.addFiles')}</GlassButton>
          <input ref={input} className="hidden" type="file" multiple onChange={(event) => void addFiles(event)} data-testid="organize-file-input" />
        </GlassCard>
      ) : <>
        <GlassCard className="flex flex-col gap-3" data-testid="organize-files">
          <h2 className="font-medium">{t('organize.files', { count: files.length })}</h2>
          <ul className="flex flex-col gap-2">
            {files.map((file) => <li key={file.id} className="flex items-center justify-between gap-3 rounded-2xl border border-line px-4 py-3 text-sm">
              <span className="min-w-0 break-all" dir="auto">{file.original_name} <span className="text-fg-2">({file.format.toUpperCase()})</span></span>
              <button type="button" aria-label={t('organize.removeFile', { name: file.original_name })} onClick={() => removeFile(file.id)} className="rounded-full p-2 hover:bg-glass-strong"><X size={16} aria-hidden /></button>
            </li>)}
          </ul>
          <GlassButton icon={<Plus size={16} aria-hidden />} onClick={() => input.current?.click()} loading={uploading} disabled={files.length >= 50}>{t('organize.addFiles')}</GlassButton>
          <input ref={input} className="hidden" type="file" multiple onChange={(event) => void addFiles(event)} data-testid="organize-file-input" />
        </GlassCard>

        <GlassCard className="flex flex-col gap-4">
          <label className="text-sm font-medium" htmlFor="organize-action">{t('organize.action')}</label>
          <select id="organize-action" className="glass rounded-2xl px-4 py-3" value={action} onChange={(event) => { setAction(event.target.value as Action); setHeaderMismatch(null) }}>
            <option value="zip">{t('organize.zip')}</option>
            {allPdf && <>
              <option value="merge" disabled={files.length < 2}>{t('organize.merge')}</option>
              <option value="split" disabled={files.length !== 1}>{t('organize.split')}</option>
              <option value="extract" disabled={files.length !== 1}>{t('organize.extract')}</option>
            </>}
            {allTables && <>
              <option value="table_merge" disabled={files.length < 2}>{t('organize.tableMerge')}</option>
              <option value="table_sheets">{t('organize.tableSheets')}</option>
              <option value="table_sheet_files">{t('organize.tableSheetFiles')}</option>
              <option value="table_split" disabled={files.length !== 1}>{t('organize.tableSplit')}</option>
              <option value="table_regions">{t('organize.tableRegions')}</option>
            </>}
          </select>
          {action === 'extract' && <label className="flex flex-col gap-2 text-sm">{t('organize.pageNumbers')}
            <input className="glass rounded-2xl px-4 py-3" value={pagesText} onChange={(event) => setPagesText(event.target.value)} placeholder="1, 3, 5" />
          </label>}
          {action === 'split' && <label className="flex flex-col gap-2 text-sm">{t('organize.pagesPerFile')}
            <input className="glass rounded-2xl px-4 py-3" type="number" min={1} max={1000} value={pagesPerFile} onChange={(event) => setPagesPerFile(Math.max(1, Math.min(1000, Number(event.target.value) || 1)))} />
          </label>}
          {action.startsWith('table_') && <>
            <label className="flex flex-col gap-2 text-sm" htmlFor="table-output-format">{t('organize.outputFormat')}
              <select id="table-output-format" className="glass rounded-2xl px-4 py-3" value={outputFormat} onChange={(event) => setOutputFormat(event.target.value as OutputFormat)}>
                {(['xlsx', 'ods', 'xls', 'csv', 'tsv'] as const).map((format) => <option key={format} value={format}>{format.toUpperCase()}</option>)}
              </select>
            </label>
            {(action === 'table_merge' || action === 'table_split') && <label className="flex items-start gap-3 text-sm">
              <input type="checkbox" checked={hasHeader} onChange={(event) => { setHasHeader(event.target.checked); setHeaderMismatch(null) }} />
              <span>{t('organize.headerRow')}</span>
            </label>}
            {action === 'table_merge' && <>
              <fieldset className="flex flex-col gap-2 text-sm">
                <legend className="font-medium">{t('organize.mergePlacement')}</legend>
                <label className="flex items-center gap-2"><input type="radio" name="table-merge-axis" value="rows" checked={mergeAxis === 'rows'} onChange={() => setMergeAxis('rows')} />{t('organize.mergeBelow')}</label>
                <label className="flex items-center gap-2"><input type="radio" name="table-merge-axis" value="columns" checked={mergeAxis === 'columns'} onChange={() => setMergeAxis('columns')} />{t('organize.mergeRight')}</label>
              </fieldset>
              <label className="flex items-start gap-3 text-sm">
                <input type="checkbox" checked={blankSeparator} onChange={(event) => setBlankSeparator(event.target.checked)} />
                <span>{mergeAxis === 'rows' ? t('organize.blankRowBetweenTables') : t('organize.blankColumnBetweenTables')}</span>
              </label>
            </>}
            {action === 'table_regions' && <label className="flex flex-col gap-2 text-sm" htmlFor="region-output">{t('organize.detectedTableDestination')}
              <select id="region-output" className="glass rounded-2xl px-4 py-3" value={regionOutput} onChange={(event) => setRegionOutput(event.target.value as 'sheets' | 'files')}>
                <option value="sheets">{t('organize.detectedTablesAsSheets')}</option>
                <option value="files">{t('organize.detectedTablesAsFiles')}</option>
              </select>
            </label>}
            <p className="hint">{t(`organize.notes.${action}`)}</p>
          </>}
          {action === 'table_split' && <label className="flex flex-col gap-2 text-sm">{t('organize.rowRanges')}
            <input className="glass rounded-2xl px-4 py-3" value={rowRangesText} onChange={(event) => setRowRangesText(event.target.value)} placeholder="1-100, 101-200" />
          </label>}
          {!action.startsWith('table_') && <p className="hint">{t(`organize.notes.${action}`)}</p>}
          {headerMismatch && action === 'table_merge' && <div role="alert" className="flex flex-col gap-3 rounded-2xl border border-amber-500/50 p-4 text-sm">
            <p className="font-semibold">{t('organize.headersDifferTitle')}</p>
            <p>{t('organize.headersDifferPrompt')}</p>
            <ul className="flex flex-col gap-2">{headerMismatch.map((table) => <li key={table.filename}><span className="font-medium">{table.filename}:</span> {table.columns.join(', ') || t('organize.noColumnNames')}</li>)}</ul>
            <div className="flex flex-wrap gap-2">
              <GlassButton size="sm" onClick={() => setHeaderMismatch(null)}>{t('organize.cancelMerge')}</GlassButton>
              <GlassButton size="sm" variant="primary" onClick={() => void start(true)}>{t('organize.continueMerge')}</GlassButton>
            </div>
          </div>}
          <GlassButton variant="primary" size="lg" disabled={!allowed || uploading || inspecting || state.phase === 'running' || headerMismatch !== null} loading={inspecting} onClick={() => void start()}>{t('organize.run')}</GlassButton>
        </GlassCard>
      </>}

      {uploadError && <ErrorNotice error={uploadError} />}
      {state.phase === 'running' && <ProcessingIndicator progress={state.progress} />}
      {state.phase === 'error' && <ErrorNotice error={state.error} onRetry={reset} />}
      {state.phase === 'done' && <ResultCard jobId={state.jobId} result={state.result} onAnother={() => { reset(); setFiles([]); setAction('zip') }} />}
    </div>
  </>
}
