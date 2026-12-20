import { ArrowDown, ArrowUp, Files, Plus, X } from 'lucide-react'
import { ChangeEvent, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ErrorNotice } from '../components/ErrorNotice'
import { GlassButton } from '../components/GlassButton'
import { GlassCard } from '../components/GlassCard'
import { ProcessingIndicator } from '../components/ProcessingIndicator'
import { ResultCard } from '../components/ResultCard'
import { ToolHeader } from '../components/ToolHeader'
import { useProcessing } from '../hooks/useProcessing'
import { ApiError, FileMeta, ImageMargin, ImageOrientation, ImagePageSize, SpreadsheetFormat, TextMergeFormat,
         TextPlanFile, TextSeparator, TextSplitMethod, deleteFile, inspectOrganize, inspectTextMerge, uploadFile } from '../services/api'

type PdfAction = 'merge' | 'split' | 'extract'
type TableAction = 'table_merge' | 'table_sheets' | 'table_sheet_files' | 'table_split' | 'table_regions'
type Action = PdfAction | TableAction | 'zip' | 'text_merge' | 'text_split' | 'image_merge'
type OutputFormat = SpreadsheetFormat

/** Formats the Organize page can merge or split as text (plus PDF through its dedicated ops). */
const TEXT_FAMILY = new Set(['txt', 'md', 'html', 'xml', 'json', 'rtf', 'odt', 'doc', 'docx', 'csv', 'tsv'])

const PLAIN_METHODS: TextSplitMethod[] = ['lines', 'chars', 'words', 'paragraphs', 'size', 'ranges']
const SPLIT_METHODS: Record<string, TextSplitMethod[]> = {
  md: [...PLAIN_METHODS, 'headings'],
  txt: PLAIN_METHODS, csv: PLAIN_METHODS, tsv: PLAIN_METHODS, log: PLAIN_METHODS,
  json: ['json_array', 'jsonl'],
  xml: ['xml_elements'],
  html: ['html_sections'],
  docx: ['doc_sections', 'doc_paragraphs', 'doc_ranges'],
  odt: ['doc_sections', 'doc_paragraphs', 'doc_ranges'],
  doc: ['doc_sections', 'doc_paragraphs', 'doc_ranges'],
  rtf: ['doc_sections', 'doc_paragraphs', 'doc_ranges'],
}
const methodsFor = (format: string): TextSplitMethod[] => SPLIT_METHODS[format] ?? []
const SIZE_METHODS = new Set(['lines', 'chars', 'words', 'paragraphs', 'size', 'json_array', 'jsonl', 'doc_paragraphs'])
const RANGE_METHODS = new Set(['ranges', 'doc_ranges'])

function parseRanges(text: string): [number, number][] | null {
  const chunks = text.split(',').map((part) => part.trim())
  if (!chunks.length || chunks.some((part) => !/^\d+\s*-\s*\d+$/.test(part))) return null
  return chunks.map((part) => part.split('-').map((value) => Number(value.trim())) as [number, number])
}

export default function OrganizePage() {
  const { t, i18n } = useTranslation()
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
  // text file management
  const [mergeFormat, setMergeFormat] = useState<TextMergeFormat>('docx')
  const [textSeparator, setTextSeparator] = useState<TextSeparator>('blank')
  const [customText, setCustomText] = useState('')
  const [splitMethod, setSplitMethod] = useState<TextSplitMethod | ''>('')
  const [splitSizeText, setSplitSizeText] = useState('100')
  const [headingLevel, setHeadingLevel] = useState(1)
  const [allowRaw, setAllowRaw] = useState(false)
  const [textPlan, setTextPlan] = useState<TextPlanFile[] | null>(null)
  // images merged into one PDF
  const [imagePageSize, setImagePageSize] = useState<ImagePageSize>('auto')
  const [imageOrientation, setImageOrientation] = useState<ImageOrientation>('auto')
  const [imageMargin, setImageMargin] = useState<ImageMargin>('none')
  const [imageQuality, setImageQuality] = useState('92')
  const { state, run, reset } = useProcessing('organize')

  const allPdf = files.length > 0 && files.every((file) => file.format === 'pdf')
  const allTables = files.length > 0 && files.every((file) => file.kind === 'spreadsheet')
  const allText = files.length > 0 && files.every((file) => TEXT_FAMILY.has(file.format))
  const allImages = files.length > 0 && files.every((file) => file.kind === 'image')
  const single = files[0]
  const allowed = action === 'zip' ? files.length > 0
    : action === 'merge' ? files.length > 1 && allPdf
      : action === 'split' || action === 'extract' ? files.length === 1 && allPdf
        : action === 'text_merge' ? files.length > 1 && allText
          : action === 'text_split' ? files.length === 1 && TEXT_FAMILY.has(single.format) && splitMethod !== ''
            : action === 'image_merge' ? allImages
              : action === 'table_merge' ? files.length > 1 && allTables
              : action === 'table_sheets' ? allTables
                : action === 'table_sheet_files' ? allTables
                  : action === 'table_split' ? files.length === 1 && allTables
                    : action === 'table_regions' ? allTables
                    : false

  function autoAction(list: FileMeta[]) {
    if (list.every((file) => file.kind === 'spreadsheet')) return list.length > 1 ? 'table_merge' : 'table_sheets'
    if (list.every((file) => file.kind === 'image')) return 'image_merge'
    if (list.every((file) => file.format === 'pdf')) return 'merge'
    if (list.every((file) => TEXT_FAMILY.has(file.format)) && list.length > 1) return 'text_merge'
    return 'zip'
  }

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
      setAction(autoAction(nextFiles) as Action)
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
    if (remaining.length) setAction(autoAction(remaining) as Action)
    reset()
  }

  function moveFile(index: number, direction: -1 | 1) {
    const target = index + direction
    if (target < 0 || target >= files.length) return
    const next = [...files]
    ;[next[index], next[target]] = [next[target], next[index]]
    setFiles(next)
  }

  function noteText(code: string) {
    const key = `organize.textNotes.${code}`
    return i18n.exists(key) ? t(key) : code
  }

  async function start(confirmedPlan = false, confirmedMismatch = false) {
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
    if (action === 'text_merge') {
      body.merge_format = mergeFormat
      body.text_separator = textSeparator
      if (textSeparator === 'custom') body.custom_text = customText
      if (!confirmedPlan) {
        setInspecting(true)
        setUploadError(null)
        try {
          const plan = await inspectTextMerge({ file_ids: files.map((file) => file.id), output_format: mergeFormat })
          setInspecting(false)
          if (plan.files.some((entry) => entry.notes.length > 0 || !entry.supported)) {
            setTextPlan(plan.files)
            return
          }
        } catch (error) {
          setInspecting(false)
          setUploadError(error instanceof ApiError ? error : new ApiError('internal'))
          return
        }
      }
    }
    if (action === 'text_split') {
      body.split_method = splitMethod
      if (SIZE_METHODS.has(splitMethod)) {
        const size = Number(splitSizeText)
        if (!Number.isInteger(size) || size < 1) {
          setUploadError(new ApiError('invalid_request'))
          return
        }
        body.split_size = size
      }
      if (RANGE_METHODS.has(splitMethod)) {
        const ranges = parseRanges(rowRangesText)
        if (!ranges || ranges.some(([start, end]) => start < 1 || end < start)) {
          setUploadError(new ApiError('invalid_row_ranges'))
          return
        }
        body.row_ranges = ranges
      }
      if (splitMethod === 'headings' || splitMethod === 'html_sections' || splitMethod === 'doc_sections') {
        body.heading_level = headingLevel
      }
      if ((splitMethod === 'json_array' || splitMethod === 'xml_elements') && allowRaw) body.allow_raw = true
    }
    if (action === 'image_merge') {
      body.image_page_size = imagePageSize
      body.image_orientation = imagePageSize === 'auto' ? 'auto' : imageOrientation
      body.image_margin = imageMargin
      body.image_quality = Number(imageQuality) || 92
    }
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
    setTextPlan(null)
    void run('organize', body)
  }

  const header = <ToolHeader icon={<Files size={24} aria-hidden />} title={t('organize.title')} description={t('tools.organize')} />
  const showReorder = action === 'text_merge' || action === 'merge' || action === 'table_merge' || action === 'zip' || action === 'image_merge'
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
            {files.map((file, index) => <li key={file.id} className="flex items-center justify-between gap-3 rounded-2xl border border-line px-4 py-3 text-sm">
              <span className="min-w-0 break-all" dir="auto">{file.original_name} <span className="text-fg-2">({file.format.toUpperCase()})</span></span>
              <span className="flex shrink-0 items-center gap-1">
                {showReorder && files.length > 1 && <>
                  <button type="button" aria-label={t('organize.moveUp', { name: file.original_name })} disabled={index === 0}
                          onClick={() => moveFile(index, -1)} className="rounded-full p-2 hover:bg-glass-strong disabled:opacity-30"><ArrowUp size={16} aria-hidden /></button>
                  <button type="button" aria-label={t('organize.moveDown', { name: file.original_name })} disabled={index === files.length - 1}
                          onClick={() => moveFile(index, 1)} className="rounded-full p-2 hover:bg-glass-strong disabled:opacity-30"><ArrowDown size={16} aria-hidden /></button>
                </>}
                <button type="button" aria-label={t('organize.removeFile', { name: file.original_name })} onClick={() => removeFile(file.id)} className="rounded-full p-2 hover:bg-glass-strong"><X size={16} aria-hidden /></button>
              </span>
            </li>)}
          </ul>
          <GlassButton icon={<Plus size={16} aria-hidden />} onClick={() => input.current?.click()} loading={uploading} disabled={files.length >= 50}>{t('organize.addFiles')}</GlassButton>
          <input ref={input} className="hidden" type="file" multiple onChange={(event) => void addFiles(event)} data-testid="organize-file-input" />
        </GlassCard>

        <GlassCard className="flex flex-col gap-4">
          <label className="text-sm font-medium" htmlFor="organize-action">{t('organize.action')}</label>
          <select id="organize-action" className="glass rounded-2xl px-4 py-3" value={action} onChange={(event) => { setAction(event.target.value as Action); setHeaderMismatch(null); setTextPlan(null) }}>
            <option value="zip">{t('organize.zip')}</option>
            {allPdf && <>
              <option value="merge" disabled={files.length < 2}>{t('organize.merge')}</option>
              <option value="split" disabled={files.length !== 1}>{t('organize.split')}</option>
              <option value="extract" disabled={files.length !== 1}>{t('organize.extract')}</option>
            </>}
            {allText && <>
              <option value="text_merge" disabled={files.length < 2}>{t('organize.textMerge')}</option>
              <option value="text_split" disabled={files.length !== 1}>{t('organize.textSplit')}</option>
            </>}
            {allImages && <option value="image_merge">{t('organize.imageMerge')}</option>}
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

          {action === 'text_merge' && <>
            <label className="flex flex-col gap-2 text-sm" htmlFor="text-merge-format">{t('organize.text.outputFormat')}
              <select id="text-merge-format" className="glass rounded-2xl px-4 py-3" value={mergeFormat} onChange={(event) => { setMergeFormat(event.target.value as TextMergeFormat); setTextPlan(null) }}>
                <option value="docx">{t('organize.text.docx')}</option>
                <option value="pdf">{t('organize.text.pdf')}</option>
                <option value="txt">{t('organize.text.txt')}</option>
              </select>
            </label>
            <fieldset className="flex flex-col gap-2 text-sm">
              <legend className="font-medium">{t('organize.text.separator')}</legend>
              {(['none', 'blank', 'page', 'custom'] as const).map((option) => <label key={option} className="flex items-center gap-2">
                <input type="radio" name="text-separator" value={option} checked={textSeparator === option} onChange={() => setTextSeparator(option)} />
                <span>{t(`organize.text.separators.${option}`)}</span>
              </label>)}
            </fieldset>
            {textSeparator === 'custom' && <label className="flex flex-col gap-2 text-sm">{t('organize.text.customText')}
              <input className="glass rounded-2xl px-4 py-3" value={customText} maxLength={2000} onChange={(event) => setCustomText(event.target.value)} />
            </label>}
          </>}

          {action === 'text_split' && <>
            <label className="flex flex-col gap-2 text-sm" htmlFor="text-split-method">{t('organize.text.method')}
              <select id="text-split-method" className="glass rounded-2xl px-4 py-3" value={splitMethod} onChange={(event) => { setSplitMethod(event.target.value as TextSplitMethod); setTextPlan(null) }}>
                <option value="">{t('organize.text.chooseMethod')}</option>
                {methodsFor(single.format).map((method) => <option key={method} value={method}>{t(`organize.text.methods.${method}`)}</option>)}
              </select>
            </label>
            {splitMethod && SIZE_METHODS.has(splitMethod) && <label className="flex flex-col gap-2 text-sm">{t(`organize.text.sizeLabels.${splitMethod}`)}
              <input className="glass rounded-2xl px-4 py-3" type="number" min={1} value={splitSizeText}
                     onChange={(event) => setSplitSizeText(event.target.value.replace(/\D/g, ''))} />
            </label>}
            {splitMethod && RANGE_METHODS.has(splitMethod) && <label className="flex flex-col gap-2 text-sm">{t('organize.text.ranges')}
              <input className="glass rounded-2xl px-4 py-3" value={rowRangesText} onChange={(event) => setRowRangesText(event.target.value)} placeholder="1-100, 101-200" />
            </label>}
            {(splitMethod === 'headings' || splitMethod === 'html_sections' || splitMethod === 'doc_sections') && <label className="flex flex-col gap-2 text-sm" htmlFor="heading-level">{t('organize.text.headingLevel')}
              <select id="heading-level" className="glass rounded-2xl px-4 py-3" value={headingLevel} onChange={(event) => setHeadingLevel(Number(event.target.value))}>
                {[1, 2, 3, 4, 5, 6].map((level) => <option key={level} value={level}>{level}</option>)}
              </select>
            </label>}
            {(splitMethod === 'json_array' || splitMethod === 'xml_elements') && <label className="flex items-start gap-3 text-sm">
              <input type="checkbox" checked={allowRaw} onChange={(event) => setAllowRaw(event.target.checked)} />
              <span>{t('organize.text.allowRaw')}</span>
            </label>}
          </>}

          {action === 'image_merge' && <>
            <label className="flex flex-col gap-2 text-sm" htmlFor="image-page-size">{t('organize.images.pageSize')}
              <select id="image-page-size" className="glass rounded-2xl px-4 py-3" value={imagePageSize}
                      onChange={(event) => { const value = event.target.value as ImagePageSize; setImagePageSize(value); if (value === 'auto') setImageOrientation('auto') }}>
                <option value="auto">{t('organize.images.sizes.auto')}</option>
                <option value="a4">{t('organize.images.sizes.a4')}</option>
                <option value="letter">{t('organize.images.sizes.letter')}</option>
              </select>
            </label>
            <label className="flex flex-col gap-2 text-sm" htmlFor="image-orientation">{t('organize.images.orientation')}
              <select id="image-orientation" className="glass rounded-2xl px-4 py-3" value={imageOrientation}
                      disabled={imagePageSize === 'auto'}
                      onChange={(event) => setImageOrientation(event.target.value as ImageOrientation)}>
                <option value="auto">{t('organize.images.orientations.auto')}</option>
                <option value="portrait">{t('organize.images.orientations.portrait')}</option>
                <option value="landscape">{t('organize.images.orientations.landscape')}</option>
              </select>
            </label>
            {imagePageSize === 'auto' && <p className="hint">{t('organize.images.orientationAutoHint')}</p>}
            <label className="flex flex-col gap-2 text-sm" htmlFor="image-margin">{t('organize.images.margin')}
              <select id="image-margin" className="glass rounded-2xl px-4 py-3" value={imageMargin}
                      onChange={(event) => setImageMargin(event.target.value as ImageMargin)}>
                <option value="none">{t('organize.images.margins.none')}</option>
                <option value="small">{t('organize.images.margins.small')}</option>
                <option value="medium">{t('organize.images.margins.medium')}</option>
                <option value="large">{t('organize.images.margins.large')}</option>
              </select>
            </label>
            <label className="flex flex-col gap-2 text-sm" htmlFor="image-quality">{t('organize.images.quality')}
              <select id="image-quality" className="glass rounded-2xl px-4 py-3" value={imageQuality}
                      onChange={(event) => setImageQuality(event.target.value)}>
                <option value="100">{t('organize.images.qualities.lossless')}</option>
                <option value="92">{t('organize.images.qualities.high')}</option>
                <option value="80">{t('organize.images.qualities.medium')}</option>
                <option value="60">{t('organize.images.qualities.lighter')}</option>
              </select>
            </label>
          </>}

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
              <GlassButton size="sm" variant="primary" onClick={() => void start(false, true)}>{t('organize.continueMerge')}</GlassButton>
            </div>
          </div>}
          {textPlan && action === 'text_merge' && <div role="alert" className="flex flex-col gap-3 rounded-2xl border border-amber-500/50 p-4 text-sm" data-testid="text-plan">
            <p className="font-semibold">{t('organize.text.planTitle')}</p>
            <p>{t('organize.text.planPrompt')}</p>
            <ul className="flex flex-col gap-2">
              {textPlan.map((entry) => <li key={entry.filename}>
                <span className="font-medium">{entry.filename}:</span>{' '}
                {!entry.supported ? t('organize.text.notSupported')
                  : entry.notes.length ? entry.notes.map((code) => noteText(code)).join(' — ')
                  : t('organize.text.planClean')}
              </li>)}
            </ul>
            <div className="flex flex-wrap gap-2">
              <GlassButton size="sm" onClick={() => setTextPlan(null)}>{t('organize.text.cancelMerge')}</GlassButton>
              <GlassButton size="sm" variant="primary" onClick={() => void start(true)}>{t('organize.text.continueMerge')}</GlassButton>
            </div>
          </div>}
          <GlassButton variant="primary" size="lg" disabled={!allowed || uploading || inspecting || state.phase === 'running' || headerMismatch !== null || textPlan !== null} loading={inspecting} onClick={() => void start()}>{t('organize.run')}</GlassButton>
        </GlassCard>
      </>}

      {uploadError && <ErrorNotice error={uploadError} />}
      {state.phase === 'running' && <ProcessingIndicator progress={state.progress} />}
      {state.phase === 'error' && <ErrorNotice error={state.error} onRetry={reset} />}
      {state.phase === 'done' && <ResultCard jobId={state.jobId} result={state.result} onAnother={() => { reset(); setFiles([]); setAction('zip') }} />}
    </div>
  </>
}
