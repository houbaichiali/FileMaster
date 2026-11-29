import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { FileMeta, getFile } from '../services/api'

export interface Origin {
  /** The file was produced by a conversion of `from` (and handed over without any re-upload). */
  from: string
}
interface Session {
  file: FileMeta | null
  origin: Origin | null
  /** True while a file kept from before a page reload is being restored from the server. */
  restoring: boolean
  setFile: (f: FileMeta | null, origin?: Origin | null) => void
}

const KEY = 'fm-session-file'
const Ctx = createContext<Session>({ file: null, origin: null, restoring: false, setFile: () => undefined })

function readStored(): { id: string; origin: Origin | null } | null {
  try {
    const raw = sessionStorage.getItem(KEY)
    const v = raw ? JSON.parse(raw) : null
    return v && typeof v.id === 'string' ? v : null
  } catch {
    return null
  }
}

/**
 * Holds the file currently being worked on so one tool can hand it to the next (dashboard -> tool,
 * conversion -> compression). Only the file *id* is kept in sessionStorage: the data lives on the server, so large
 * files are never copied through the browser and the file survives navigation and page reloads.
 */
export function FileSessionProvider({ children }: { children: ReactNode }) {
  const [file, setFileState] = useState<FileMeta | null>(null)
  const [origin, setOrigin] = useState<Origin | null>(null)
  const [restoring, setRestoring] = useState(() => readStored() !== null)

  const setFile = useCallback((f: FileMeta | null, o: Origin | null = null) => {
    setFileState(f)
    setOrigin(f ? o : null)
    try {
      if (f) sessionStorage.setItem(KEY, JSON.stringify({ id: f.id, origin: o }))
      else sessionStorage.removeItem(KEY)
    } catch {
      /* storage unavailable: the in-memory session still works */
    }
  }, [])

  useEffect(() => {
    const stored = readStored()
    if (!stored) return
    let alive = true
    getFile(stored.id)
      .then((meta) => {
        if (!alive) return
        setFileState(meta)
        setOrigin(stored.origin)
      })
      .catch(() => {
        try {
          sessionStorage.removeItem(KEY) // expired on the server
        } catch {
          /* ignore */
        }
      })
      .finally(() => alive && setRestoring(false))
    return () => {
      alive = false
    }
  }, [])

  const value = useMemo(() => ({ file, origin, restoring, setFile }), [file, origin, restoring, setFile])
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export const useFileSession = () => useContext(Ctx)
