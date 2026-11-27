import { z } from 'zod';

const envSchema = z.object({
  PORT: z.coerce.number().default(3000),
  DATABASE_URL: z.string().default('postgres://medvault:medvault@localhost:5432/medvault'),

  // kb holds the storage connection; MedVault reads files only through kb's /v1 API.
  KB_URL: z.string().url(),
  // App token from `kb app add medvault --grant <source>:<folder>` (starts with kbapp_).
  KB_TOKEN: z.string().startsWith('kbapp_', 'KB_TOKEN must be a kb app token (kbapp_...)'),
  // How often to read kb's change feed.
  SCAN_INTERVAL_SECONDS: z.coerce.number().int().positive().default(60),

  // Which AI kb uses to read documents, unless a person picks another. kb holds the API
  // key (ANTHROPIC_API_KEY) and the Ollama address (KB_OLLAMA_URL); MedVault never calls an AI.
  AI_PROVIDER: z.enum(['claude', 'ollama', 'mock']).default('claude'),
  CLAUDE_MODEL: z.string().default('claude-opus-5-5'),
  CLAUDE_EFFORT: z.enum(['low', 'medium', 'high', 'xhigh', 'max']).default('high'),
  // A vision model available in kb's Ollama, e.g. `ollama pull qwen2.5vl:7b`.
  OLLAMA_MODEL: z.string().default('qwen2.5vl:7b'),

  APP_PASSWORD: z.string().min(8, 'APP_PASSWORD must be at least 8 characters'),
  JWT_SECRET: z.string().min(32, 'JWT_SECRET must be at least 32 characters'),

  // Built Vue app to serve; empty disables static serving (dev uses `npm run dev` in web/).
  WEB_DIST: z.string().default(''),
  // Address people use to open MedVault, e.g. http://192.168.1.103:8090. Used in links returned over MCP.
  PUBLIC_URL: z.string().default(''),
  // Bearer token for agents using the MCP endpoint (/api/mcp). Empty disables MCP.
  MCP_TOKEN: z
    .string()
    .default('')
    .refine((t) => t === '' || t.length >= 24, 'MCP_TOKEN must be at least 24 characters'),
});

export type AppConfig = z.infer<typeof envSchema>;

export function loadConfig(env: NodeJS.ProcessEnv = process.env): AppConfig {
  if (env === process.env) {
    try {
      process.loadEnvFile(); // .env in the working directory, for local development
    } catch {
      // no .env file: configuration comes from the real environment
    }
  }
  const parsed = envSchema.safeParse(env);
  if (!parsed.success) {
    const issues = parsed.error.issues.map((i) => `  ${i.path.join('.')}: ${i.message}`).join('\n');
    throw new Error(`Invalid configuration:\n${issues}`);
  }
  return parsed.data;
}

export const CONFIG = Symbol('CONFIG');
