import { Global, Inject, Injectable, Logger, Module, OnApplicationShutdown, OnModuleInit } from '@nestjs/common';
import { drizzle, NodePgDatabase } from 'drizzle-orm/node-postgres';
import { migrate } from 'drizzle-orm/node-postgres/migrator';
import path from 'node:path';
import pg from 'pg';
import { CONFIG } from '../config.js';
import type { AppConfig } from '../config.js';
import * as schema from './schema.js';

export type Db = NodePgDatabase<typeof schema>;
export const DB = Symbol('DB');
const POOL = Symbol('POOL');

@Injectable()
class Migrator implements OnModuleInit, OnApplicationShutdown {
  private readonly log = new Logger('Database');
  constructor(
    @Inject(DB) private readonly db: Db,
    @Inject(POOL) private readonly pool: pg.Pool,
  ) {}

  async onModuleInit() {
    const migrationsFolder = path.resolve(import.meta.dirname, '../../drizzle');
    await migrate(this.db, { migrationsFolder });
    this.log.log('Migrations applied');
  }

  async onApplicationShutdown() {
    await this.pool.end();
  }
}

@Global()
@Module({
  providers: [
    {
      provide: POOL,
      inject: [CONFIG],
      useFactory: (config: AppConfig) => new pg.Pool({ connectionString: config.DATABASE_URL }),
    },
    {
      provide: DB,
      inject: [POOL],
      useFactory: (pool: pg.Pool): Db => drizzle(pool, { schema }),
    },
    Migrator,
  ],
  exports: [DB],
})
export class DbModule {}
