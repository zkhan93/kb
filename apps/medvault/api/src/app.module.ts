import { Controller, Get, Global, Module } from '@nestjs/common';
import { APP_GUARD } from '@nestjs/core';
import { JwtModule } from '@nestjs/jwt';
import { ScheduleModule } from '@nestjs/schedule';
import { ServeStaticModule } from '@nestjs/serve-static';
import { AuthController, AuthGuard, Public } from './auth/auth.js';
import { CONFIG, loadConfig } from './config.js';
import { DbModule } from './db/db.module.js';
import { McpController } from './mcp/mcp.controller.js';
import { RecordsController } from './records/records.controller.js';
import { RecordsService } from './records/records.service.js';
import { ExtractionService } from './kb/extraction.service.js';
import { KbClient } from './kb/kb.client.js';
import { KbSync } from './kb/kb.sync.js';

const config = loadConfig();

@Controller('health')
class HealthController {
  @Public()
  @Get()
  health() {
    return { ok: true };
  }
}

@Global()
@Module({ providers: [{ provide: CONFIG, useValue: config }], exports: [CONFIG] })
class ConfigModule {}

@Module({
  imports: [
    ConfigModule,
    DbModule,
    ScheduleModule.forRoot(),
    JwtModule.register({ global: true, secret: config.JWT_SECRET, signOptions: { expiresIn: '30d' } }),
    ...(config.WEB_DIST ? [ServeStaticModule.forRoot({ rootPath: config.WEB_DIST, exclude: ['/api/{*path}'] })] : []),
  ],
  controllers: [HealthController, AuthController, RecordsController, McpController],
  providers: [
    { provide: APP_GUARD, useClass: AuthGuard },
    KbClient,
    ExtractionService,
    KbSync,
    RecordsService,
  ],
})
export class AppModule {}
