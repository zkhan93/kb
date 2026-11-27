CREATE TABLE "allergies" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"document_id" integer NOT NULL,
	"page" integer,
	"substance" text NOT NULL,
	"reaction" text,
	"severity" text
);
--> statement-breakpoint
CREATE TABLE "conditions" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"document_id" integer NOT NULL,
	"page" integer,
	"name" text NOT NULL,
	"icd10" text,
	"onset_date" date,
	"status" text
);
--> statement-breakpoint
CREATE TABLE "documents" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"path" text NOT NULL,
	"missing" boolean DEFAULT false NOT NULL,
	"original_name" text NOT NULL,
	"sha256" text NOT NULL,
	"mime_type" text NOT NULL,
	"size_bytes" integer NOT NULL,
	"status" text DEFAULT 'queued' NOT NULL,
	"error" text,
	"verified" boolean DEFAULT false NOT NULL,
	"doc_date" date,
	"doc_type" text,
	"title" text,
	"provider" text,
	"summary" text,
	"patient_name_on_doc" text,
	"ai_provider" text,
	"ai_model" text,
	"kb_run_id" text,
	"stale" boolean DEFAULT false NOT NULL,
	"extraction" jsonb,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "files" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"kb_document_id" text NOT NULL,
	"source_id" text NOT NULL,
	"path" text NOT NULL,
	"sha256" text NOT NULL,
	"kb_version_id" text NOT NULL,
	"document_id" integer,
	"seen_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "immunizations" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"document_id" integer NOT NULL,
	"page" integer,
	"vaccine" text NOT NULL,
	"date" date,
	"dose_number" text
);
--> statement-breakpoint
CREATE TABLE "medications" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"document_id" integer NOT NULL,
	"page" integer,
	"name" text NOT NULL,
	"dose" text,
	"frequency" text,
	"route" text,
	"instructions" text,
	"start_date" date,
	"end_date" date,
	"status" text
);
--> statement-breakpoint
CREATE TABLE "observations" (
	"id" serial PRIMARY KEY NOT NULL,
	"person_id" integer NOT NULL,
	"document_id" integer NOT NULL,
	"page" integer,
	"name" text NOT NULL,
	"canonical_name" text NOT NULL,
	"loinc" text,
	"category" text,
	"value" double precision,
	"value_text" text,
	"unit" text,
	"ref_low" double precision,
	"ref_high" double precision,
	"ref_text" text,
	"flag" text,
	"effective_date" date
);
--> statement-breakpoint
CREATE TABLE "people" (
	"id" serial PRIMARY KEY NOT NULL,
	"name" text NOT NULL,
	"paths" text[] DEFAULT '{}'::text[] NOT NULL,
	"birth_date" date,
	"sex" text,
	"relation" text,
	"ai_provider" text,
	"notes" text,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "settings" (
	"key" text PRIMARY KEY NOT NULL,
	"value" text NOT NULL
);
--> statement-breakpoint
ALTER TABLE "allergies" ADD CONSTRAINT "allergies_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "allergies" ADD CONSTRAINT "allergies_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "conditions" ADD CONSTRAINT "conditions_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "conditions" ADD CONSTRAINT "conditions_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "documents" ADD CONSTRAINT "documents_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "files" ADD CONSTRAINT "files_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "files" ADD CONSTRAINT "files_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "immunizations" ADD CONSTRAINT "immunizations_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "immunizations" ADD CONSTRAINT "immunizations_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "medications" ADD CONSTRAINT "medications_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "medications" ADD CONSTRAINT "medications_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "observations" ADD CONSTRAINT "observations_person_id_people_id_fk" FOREIGN KEY ("person_id") REFERENCES "public"."people"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "observations" ADD CONSTRAINT "observations_document_id_documents_id_fk" FOREIGN KEY ("document_id") REFERENCES "public"."documents"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE UNIQUE INDEX "documents_person_sha_idx" ON "documents" USING btree ("person_id","sha256");--> statement-breakpoint
CREATE INDEX "documents_person_date_idx" ON "documents" USING btree ("person_id","doc_date");--> statement-breakpoint
CREATE UNIQUE INDEX "files_person_kbdoc_idx" ON "files" USING btree ("person_id","kb_document_id");--> statement-breakpoint
CREATE INDEX "files_document_idx" ON "files" USING btree ("document_id");--> statement-breakpoint
CREATE INDEX "observations_person_name_idx" ON "observations" USING btree ("person_id","canonical_name");