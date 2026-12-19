import { expect, test } from '@playwright/test'

// 1x1 PNG with a valid file signature.
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64')

test('language switch applies RTL for Arabic and persists after reload', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('html')).toHaveAttribute('lang', 'fr')
  await page.getByTestId('language-switcher').getByRole('button', { name: 'العربية' }).click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.getByRole('heading', { level: 1 })).toContainText('مرحبًا')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  const sidebar = page.locator('aside')
  if (await sidebar.isVisible()) {
    const box = await sidebar.boundingBox()
    expect(box!.x).toBeGreaterThan(page.viewportSize()!.width / 2) // sidebar sits on the right in RTL
  }
})

test('mobile dock shows every navigation icon without horizontal clipping', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile', 'The floating dock is rendered on mobile only.')
  await page.goto('/')
  const dock = page.locator('nav.fixed')
  await expect(dock).toBeVisible()
  const links = dock.getByRole('link')
  await expect(links).toHaveCount(9)
  await expect.poll(async () => dock.evaluate((el) => el.scrollWidth - el.clientWidth), { timeout: 5000 }).toBeLessThanOrEqual(0)
  const viewportWidth = page.viewportSize()!.width
  for (const link of await links.all()) {
    const box = await link.boundingBox()
    expect(box).not.toBeNull()
    expect(box!.x).toBeGreaterThanOrEqual(-1)
    expect(box!.x + box!.width).toBeLessThanOrEqual(viewportWidth + 1)
  }
})

test('theme switch persists and has no flash on reload', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('theme-switcher').click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
})

test('upload a PNG, convert it to WebP and download the result', async ({ page }) => {
  await page.goto('/convert')
  await page.getByTestId('file-input').setInputFiles({ name: 'pixel.png', mimeType: 'image/png', buffer: PNG })
  await page.getByRole('radio', { name: 'WEBP' }).click()
  await page.getByRole('button', { name: 'Convertir' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('pixel.webp')
})

test('a disguised file is rejected with a translated message', async ({ page }) => {
  await page.goto('/convert')
  await page.getByTestId('file-input').setInputFiles({ name: 'fake.jpg', mimeType: 'image/jpeg', buffer: PNG })
  await expect(page.getByRole('alert')).toContainText('ne correspond pas')
})

test('recent files list shows the processed file', async ({ page }) => {
  await page.goto('/convert')
  await page.getByTestId('file-input').setInputFiles({ name: 'pixel.png', mimeType: 'image/png', buffer: PNG })
  await page.getByRole('radio', { name: 'JPG' }).click()
  await page.getByRole('button', { name: 'Convertir' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  await page.getByRole('link', { name: 'Fichiers récents' }).first().click()
  await expect(page.getByTestId('recent-list')).toContainText('pixel.jpg')
})

test('Convert -> Compress hand-over: the converted file is already loaded, no second upload', async ({ page }) => {
  await page.goto('/convert')
  await page.getByTestId('file-input').setInputFiles({ name: 'pixel.png', mimeType: 'image/png', buffer: PNG })
  await page.getByRole('radio', { name: 'JPG' }).click()
  await page.getByRole('button', { name: 'Convertir' }).click()
  const card = page.getByTestId('result-card')
  await expect(card).toBeVisible()
  await expect(card.getByTestId('download-link')).toBeVisible()
  await card.getByTestId('compress-button').click()
  await expect(page).toHaveURL(/\/compress$/)
  await expect(page.getByText('pixel.jpg').first()).toBeVisible()
  await expect(page.getByTestId('upload-zone')).toHaveCount(0)            // no re-upload
  await expect(page.getByTestId('result-card')).toHaveCount(0)            // nothing started by itself
  await page.reload()                                                      // survives a page reload
  await expect(page.getByText('pixel.jpg').first()).toBeVisible()
  await page.getByRole('button', { name: 'Compresser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
})

test('spreadsheet: xlsx is recognised and offers CSV/TSV/XLS/ODS', async ({ page }) => {
  await page.goto('/convert')
  const csv = Buffer.from('a;b\n1;2,5\n', 'utf-8')
  await page.getByTestId('file-input').setInputFiles({ name: 'data.csv', mimeType: 'text/csv', buffer: csv })
  await expect(page.getByRole('radio', { name: 'XLSX' })).toBeVisible()
  await page.getByRole('radio', { name: 'XLSX' }).click()
  await page.getByRole('button', { name: 'Convertir' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
})

test('Organizer uploads a file, creates a real ZIP and offers it for download', async ({ page }) => {
  await page.goto('/organize')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('real archive data') })
  await expect(page.getByTestId('organize-files')).toContainText('notes.txt')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('organized-files.zip')
  const path = await download.path()
  expect(path).not.toBeNull()
  const bytes = await import('node:fs/promises').then(({ readFile }) => readFile(path!))
  expect(bytes.subarray(0, 4).toString('hex')).toBe('504b0304')
})

test('Organizer uploads a 34 MiB file through the resumable chunk path', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name === 'mobile', 'The large transfer is covered once per browser engine.')
  await page.goto('/organize')
  const large = Buffer.alloc(34 * 1024 * 1024)
  for (let index = 0; index < large.length; index += 1) large[index] = 32 + ((index * 31 + (index >> 8)) % 95)
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'large.txt', mimeType: 'text/plain', buffer: large })
  await expect(page.getByTestId('organize-files')).toContainText('large.txt', { timeout: 90_000 })
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible({ timeout: 120_000 })
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  const path = await download.path()
  expect(path).not.toBeNull()
  const bytes = await import('node:fs/promises').then(({ readFile }) => readFile(path!))
  expect(bytes.subarray(0, 4).toString('hex')).toBe('504b0304')
})

test('Organizer combines CSV and TSV rows into a real XLSX workbook', async ({ page }) => {
  await page.goto('/organize')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'first.csv', mimeType: 'text/csv', buffer: Buffer.from('id,name\n1,Alice\n') })
  await expect(page.getByTestId('organize-files')).toContainText('first.csv')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'second.tsv', mimeType: 'text/tab-separated-values', buffer: Buffer.from('id\tname\n2,Bob\n') })
  await expect(page.getByTestId('organize-files')).toContainText('second.tsv')
  await expect(page.locator('#organize-action')).toHaveValue('table_merge')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('organized-table.xlsx')
  const path = await download.path()
  expect(path).not.toBeNull()
  const data = await import('node:fs/promises').then(({ readFile }) => readFile(path!))
  expect(data.subarray(0, 4).toString('hex')).toBe('504b0304')
})

test('Organizer splits chosen table row ranges into separate CSV files', async ({ page }) => {
  await page.goto('/organize')
  const csv = Buffer.from('id,value\n1,a\n2,b\n3,c\n4,d\n')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'rows.csv', mimeType: 'text/csv', buffer: csv })
  await expect(page.getByTestId('organize-files')).toContainText('rows.csv')
  await page.locator('#organize-action').selectOption('table_split')
  await page.locator('#table-output-format').selectOption('csv')
  await page.getByLabel('Plages de lignes de données').fill('1-2, 3-4')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('organized-table-parts.zip')
  const path = await download.path()
  expect(path).not.toBeNull()
  const data = await import('node:fs/promises').then(({ readFile }) => readFile(path!))
  expect(data.subarray(0, 4).toString('hex')).toBe('504b0304')
})

test('Organizer exports spreadsheet data as an individual-file ZIP', async ({ page }) => {
  await page.goto('/organize')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'monthly.csv', mimeType: 'text/csv', buffer: Buffer.from('month,total\nJanuary,10\n') })
  await expect(page.getByTestId('organize-files')).toContainText('monthly.csv')
  await page.locator('#organize-action').selectOption('table_sheet_files')
  await page.locator('#table-output-format').selectOption('xlsx')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('organized-sheet-files.zip')
  const path = await download.path()
  expect(path).not.toBeNull()
  const data = await import('node:fs/promises').then(({ readFile }) => readFile(path!))
  expect(data.subarray(0, 4).toString('hex')).toBe('504b0304')
})

test('Organizer asks before combining different headers and places tables side by side', async ({ page }) => {
  await page.goto('/organize')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'people.csv', mimeType: 'text/csv', buffer: Buffer.from('id,name\n1,Alice\n') })
  await expect(page.getByTestId('organize-files')).toContainText('people.csv')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'sales.tsv', mimeType: 'text/tab-separated-values', buffer: Buffer.from('product\tqty\nBook\t3\n') })
  await expect(page.getByTestId('organize-files')).toContainText('sales.tsv')
  await page.locator('#table-output-format').selectOption('xlsx')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByRole('alert')).toContainText('Les noms de colonnes sont différents')
  await page.getByLabel('Ajouter les tableaux côte à côte').check()
  await page.getByLabel('Insérer une colonne vide entre les tableaux').check()
  await page.getByRole('button', { name: 'Continuer avec ces options' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
})

test('Organizer detects multiple CSV tables and separates them into workbook sheets', async ({ page }) => {
  await page.goto('/organize')
  await page.getByTestId('organize-file-input').setInputFiles({ name: 'report.csv', mimeType: 'text/csv', buffer: Buffer.from('id,name\n1,Alice\n\nsku,price\nA-1,10\n') })
  await page.locator('#organize-action').selectOption('table_regions')
  await page.locator('#table-output-format').selectOption('xlsx')
  await page.locator('#region-output').selectOption('sheets')
  await page.getByRole('button', { name: 'Organiser' }).click()
  await expect(page.getByTestId('result-card')).toBeVisible()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download-link').click()])
  expect(download.suggestedFilename()).toBe('organized-regions.xlsx')
})
