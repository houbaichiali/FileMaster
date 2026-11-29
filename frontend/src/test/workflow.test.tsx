import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { vi } from 'vitest'
import i18n from '../i18n'
import * as api from '../services/api'
import { FileMeta, Job, JobResult } from '../services/api'
import { imageMeta, renderApp, sheetMeta } from './utils'

vi.mock('../services/api', async (orig) => {
  const real = await orig<typeof import('../services/api')>()
  return {
    ...real,
    uploadFile: vi.fn(), startJob: vi.fn(), pollJob: vi.fn(), isJobAvailable: vi.fn(async () => true), deleteFile: vi.fn(async () => undefined),
    adoptJob: vi.fn(), getFile: vi.fn(),
    getFormats: vi.fn(async () => ({ conversions: {}, max_upload_mb: 20, ttl_minutes: 60, levels: [] })),
    getHealth: vi.fn(async () => ({ status: 'ok', ffmpeg: true, ffprobe: true })),
  }
})
const m = vi.mocked(api)

const CONVERT_JOB = 'c0'.repeat(16)
const COMPRESS_JOB = 'd0'.repeat(16)
const ADOPTED: FileMeta = { ...imageMeta, id: 'e'.repeat(32), original_name: 'photo.jpg', format: 'jpg', size: 51200, targets: ['png', 'webp', 'bmp', 'tiff'] }

const result = (over: Partial<JobResult> = {}): JobResult => ({
  filename: 'photo.jpg', original_name: 'photo.png', format: 'jpg', mime: 'image/jpeg', size: 51200, original_size: 204800,
  saved_bytes: 153600, saved_percent: 75, previewable: true, kind: 'image', compressible: true, warnings: [], details: { quality: 92 }, ...over,
})
const doneJob = (id: string, r: JobResult): Job => ({ id, kind: 'convert', state: 'done', progress: 1, error: null, result: r })
const file = (name = 'photo.png') => new File([new Uint8Array(10)], name, { type: 'image/png' })

/** Upload imageMeta, pick JPG and convert; leaves the result card on screen. */
async function convertImage(user: ReturnType<typeof userEvent.setup>, r = result()) {
  m.uploadFile.mockResolvedValue(imageMeta)
  m.startJob.mockResolvedValueOnce(CONVERT_JOB)
  m.pollJob.mockImplementationOnce(async (_id, onUpdate) => { const j = doneJob(CONVERT_JOB, r); onUpdate(j); return j })
  await user.upload(await screen.findByTestId('file-input'), file())
  await user.click(await screen.findByRole('radio', { name: 'JPG' }))
  await user.click(screen.getByRole('button', { name: 'Convertir' }))
  return screen.findByTestId('result-card')
}

beforeEach(() => { vi.clearAllMocks(); m.adoptJob.mockResolvedValue(ADOPTED) })

describe('conversion result: Download and Compress', () => {
  it('offers both actions; Download is a direct link and never starts anything', async () => {
    const user = userEvent.setup()
    renderApp('/convert')
    const card = await convertImage(user)
    const link = within(card).getByTestId('download-link')
    expect(link).toHaveAttribute('href', `/api/jobs/${CONVERT_JOB}/download`)
    expect(link).toHaveAttribute('download', 'photo.jpg')
    expect(within(card).getByTestId('compress-button')).toBeEnabled()
    expect(within(card).getByRole('button', { name: 'Compresser' })).toBeInTheDocument()
    expect(m.adoptJob).not.toHaveBeenCalled()                     // not forced
    expect(m.startJob).toHaveBeenCalledTimes(1)                   // only the conversion, no compression
  })

  it('Compress goes straight to the Compression page with the converted file already loaded', async () => {
    const user = userEvent.setup()
    renderApp('/convert')
    const card = await convertImage(user)
    await user.click(within(card).getByTestId('compress-button'))
    expect(await screen.findByRole('heading', { level: 1, name: 'Compresser un fichier' })).toBeInTheDocument()
    expect(m.adoptJob).toHaveBeenCalledWith(CONVERT_JOB)
    expect(await screen.findByText('photo.jpg')).toBeInTheDocument()                       // converted file shown with its info
    expect(screen.getByText(/JPG/)).toBeInTheDocument()
    expect(screen.queryByTestId('upload-zone')).not.toBeInTheDocument()                   // no second upload step
    expect(m.uploadFile).toHaveBeenCalledTimes(1)                                         // only the original upload ever happened
    expect(screen.getByTestId('from-conversion')).toHaveTextContent('« photo.jpg » vient d’être converti')
    // the user stays in control: nothing is compressed on arrival, settings are all there
    expect(m.startJob).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('radio', { name: /Faible/ })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /Élevée/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Compresser' })).toBeEnabled()
  })

  it('compression starts only on request, on the transferred file, and its result can be downloaded', async () => {
    const user = userEvent.setup()
    renderApp('/convert')
    const card = await convertImage(user)
    await user.click(within(card).getByTestId('compress-button'))
    await screen.findByTestId('from-conversion')

    m.startJob.mockResolvedValueOnce(COMPRESS_JOB)
    m.pollJob.mockImplementationOnce(async (_id, onUpdate) => {
      const j = doneJob(COMPRESS_JOB, result({ filename: 'photo_compressed.jpg', original_size: 51200, size: 20480, saved_bytes: 30720, saved_percent: 60, details: { quality: 62, scale: 0.85 } }))
      onUpdate(j)
      return j
    })
    await user.click(screen.getByRole('radio', { name: /Élevée/ }))
    await user.click(screen.getByRole('button', { name: 'Compresser' }))
    expect(m.startJob).toHaveBeenLastCalledWith('compress', { file_id: ADOPTED.id, level: 'high' })
    const done = await screen.findByTestId('result-card')
    expect(within(done).getByText('60 % plus léger')).toBeInTheDocument()
    expect(within(done).getByText('50 KB')).toBeInTheDocument()                          // original size = the converted file
    expect(within(done).getByTestId('download-link')).toHaveAttribute('href', `/api/jobs/${COMPRESS_JOB}/download`)
    expect(within(done).queryByTestId('compress-button')).not.toBeInTheDocument()        // no compress-of-a-compression loop
    expect(m.uploadFile).toHaveBeenCalledTimes(1)
  })

  it('keeps the file while navigating around and offers it again on the Convert page', async () => {
    const user = userEvent.setup()
    renderApp('/convert')
    await user.click(within(await convertImage(user)).getByTestId('compress-button'))
    await screen.findByTestId('from-conversion')
    await user.click(screen.getAllByRole('link', { name: 'Réglages' })[0])
    await screen.findByRole('heading', { level: 1, name: 'Réglages' })
    await user.click(screen.getAllByRole('link', { name: 'Compresser' })[0])
    expect(await screen.findByText('photo.jpg')).toBeInTheDocument()
    expect(screen.queryByTestId('upload-zone')).not.toBeInTheDocument()
    await user.click(screen.getAllByRole('link', { name: 'Convertir' })[0])
    expect(await screen.findByText('photo.jpg')).toBeInTheDocument()                     // ready for a further conversion
    expect(screen.getAllByRole('radio').map((r) => r.textContent)).toEqual(['PNG', 'WEBP', 'BMP', 'TIFF'])
  })

  it('disables Compress with an explanation when the converted format cannot be compressed', async () => {
    const user = userEvent.setup()
    renderApp('/convert')
    const card = await convertImage(user, result({ filename: 'note.docx', format: 'docx', kind: 'document', compressible: false, previewable: false }))
    expect(within(card).getByTestId('compress-button')).toBeDisabled()
    expect(within(card).getByTestId('cannot-compress')).toHaveTextContent('Ce format ne peut pas être compressé.')
    expect(within(card).getByTestId('download-link')).toBeInTheDocument()                // Download is unaffected
    await user.click(within(card).getByTestId('compress-button'))
    expect(m.adoptJob).not.toHaveBeenCalled()
  })

  it('shows a loading state, then a translated error, if the hand-over fails; the result stays downloadable', async () => {
    const user = userEvent.setup()
    let fail: (e: unknown) => void = () => undefined
    m.adoptJob.mockReturnValue(new Promise((_, reject) => { fail = reject }))
    renderApp('/convert')
    const card = await convertImage(user)
    await user.click(within(card).getByTestId('compress-button'))
    expect(within(card).getByTestId('compress-button')).toBeDisabled()                   // loading
    expect(within(card).getByTestId('compress-button')).toHaveAttribute('aria-busy', 'true')
    await act(async () => fail(new api.ApiError('file_not_found', {}, 404)))
    expect(await within(card).findByRole('alert')).toHaveTextContent('Ce fichier a expiré ou a été supprimé')
    expect(screen.getByRole('heading', { level: 1, name: 'Convertir un fichier' })).toBeInTheDocument()  // did not navigate
    expect(within(card).getByTestId('download-link')).toBeInTheDocument()
    expect(within(card).getByTestId('compress-button')).toBeEnabled()                    // can retry
  })

  it('restores the transferred file after a page reload (only its id is kept, never the data)', async () => {
    sessionStorage.setItem('fm-session-file', JSON.stringify({ id: ADOPTED.id, origin: { from: 'photo.png' } }))
    m.getFile.mockResolvedValue(ADOPTED)
    renderApp('/compress')
    expect(await screen.findByText('photo.jpg')).toBeInTheDocument()
    expect(m.getFile).toHaveBeenCalledWith(ADOPTED.id)
    expect(screen.queryByTestId('upload-zone')).not.toBeInTheDocument()
    expect(screen.getByTestId('from-conversion')).toBeInTheDocument()
    expect(m.uploadFile).not.toHaveBeenCalled()
    expect(JSON.stringify(sessionStorage)).not.toMatch(/base64|data:/)                    // no file content in browser storage
  })

  it('falls back to the upload zone when the stored file expired on the server', async () => {
    sessionStorage.setItem('fm-session-file', JSON.stringify({ id: ADOPTED.id, origin: null }))
    m.getFile.mockRejectedValue(new api.ApiError('file_not_found', {}, 404))
    renderApp('/compress')
    expect(await screen.findByTestId('upload-zone')).toBeInTheDocument()
    expect(sessionStorage.getItem('fm-session-file')).toBeNull()
  })

  it('works in Arabic (RTL) too', async () => {
    const user = userEvent.setup()
    await act(() => i18n.changeLanguage('ar'))
    renderApp('/convert')
    m.uploadFile.mockResolvedValue(imageMeta)
    m.startJob.mockResolvedValueOnce(CONVERT_JOB)
    m.pollJob.mockImplementationOnce(async (_i, onUpdate) => { const j = doneJob(CONVERT_JOB, result()); onUpdate(j); return j })
    await user.upload(await screen.findByTestId('file-input'), file())
    await user.click(await screen.findByRole('radio', { name: 'JPG' }))
    await user.click(screen.getByRole('button', { name: 'تحويل' }))
    const card = await screen.findByTestId('result-card')
    expect(document.documentElement.dir).toBe('rtl')
    expect(within(card).getByRole('button', { name: 'ضغط' })).toBeInTheDocument()
    expect(within(card).getByTestId('download-link')).toHaveTextContent('تنزيل')
    await user.click(within(card).getByRole('button', { name: 'ضغط' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'ضغط ملف' })).toBeInTheDocument()
  })
})

describe('spreadsheets and warnings in the UI', () => {
  it('lists only the real targets for a spreadsheet and explains what is preserved', async () => {
    const user = userEvent.setup()
    m.uploadFile.mockResolvedValue(sheetMeta)
    renderApp('/convert')
    await user.upload(await screen.findByTestId('file-input'), new File([new Uint8Array(4)], 'ventes.xlsx'))
    expect((await screen.findAllByText('ventes.xlsx')).length).toBeGreaterThan(0)
    expect(screen.getAllByRole('radio').map((r) => r.textContent)).toEqual(['CSV', 'TSV', 'XLS', 'ODS'])
    expect(screen.getByText(/conservent les valeurs, formules, styles de cellules/)).toBeInTheDocument()
  })

  it('shows conversion warnings in the user language and the result is downloadable even when compression is unavailable', async () => {
    const user = userEvent.setup()
    m.uploadFile.mockResolvedValue(sheetMeta)
    m.startJob.mockResolvedValueOnce(CONVERT_JOB)
    m.pollJob.mockImplementationOnce(async (_i, onUpdate) => {
      const j = doneJob(CONVERT_JOB, result({ filename: 'ventes.zip', format: 'zip', kind: 'document', compressible: false, previewable: false, warnings: ['multi_sheet_zip', 'xls_formulas_values_only'], details: { sheets: 2, rows: 12, encoding: 'utf-8-sig' } }))
      onUpdate(j)
      return j
    })
    renderApp('/convert')
    await user.upload(await screen.findByTestId('file-input'), new File([new Uint8Array(4)], 'ventes.xlsx'))
    await user.click(await screen.findByRole('radio', { name: 'CSV' }))
    await user.click(screen.getByRole('button', { name: 'Convertir' }))
    const card = await screen.findByTestId('result-card')
    const warnings = within(within(card).getByTestId('result-warnings')).getAllByRole('listitem').map((li) => li.textContent)
    expect(warnings).toEqual([expect.stringContaining('chaque feuille a été exportée dans son propre fichier'), expect.stringContaining('Le format XLS ne permet pas de lire les formules')])
    await waitFor(() => expect(within(card).getByTestId('download-link')).toHaveAttribute('download', 'ventes.zip'))
    expect(within(card).getByTestId('compress-button')).toBeDisabled()
  })
})
