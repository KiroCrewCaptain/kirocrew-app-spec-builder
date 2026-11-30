import { useQuery } from '@tanstack/react-query'
import { specApi } from './api'

/** One row of the host's model list, as `GET /api/models` answers it. */
export interface ModelInfo {
  name: string
  description?: string
}

const AUTO_ONLY: ModelInfo[] = [{ name: 'auto', description: '' }]

/**
 * The settings model picker's list: the host's `GET /api/models`, the list the
 * built-in read through the dashboard's shared `useAvailableModels()`. The
 * manifest declares that one path as an exact entry (`=/api/models`), as the
 * built-in's copy does, so the scoped client reads it and nothing beside it.
 * Until it arrives, or when the host cannot list models, only `auto` is known,
 * and the picker offers just "Default (inherit)".
 */
export function useAvailableModels(): ModelInfo[] {
  const { data } = useQuery<ModelInfo[]>({
    queryKey: ['spec-builder', 'available-models'],
    queryFn: async ({ signal }) => {
      const rows: unknown = await specApi.models(signal)
      return Array.isArray(rows)
        ? rows.filter((r): r is ModelInfo => !!r && typeof (r as ModelInfo).name === 'string')
        : AUTO_ONLY
    },
    staleTime: 60_000,
    retry: false,
  })
  return data ?? AUTO_ONLY
}
