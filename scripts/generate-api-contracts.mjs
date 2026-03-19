import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const workspaceRoot = path.resolve(__dirname, "..");
const outputPath = path.join(
  workspaceRoot,
  "src",
  "packages",
  "api-types",
  "src",
  "index.ts"
);

const args = new Set(process.argv.slice(2));
const checkMode = args.has("--check");

function findPythonExecutable() {
  const candidates = [
    process.env.PERSISTAG_PYTHON,
    path.join(workspaceRoot, ".venv", "Scripts", "python.exe"),
    path.join(workspaceRoot, ".venv", "bin", "python"),
    "python3",
    "python",
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (candidate.includes(path.sep) && !existsSync(candidate)) {
      continue;
    }

    const probe = spawnSync(candidate, ["-c", "import sys; print(sys.executable)"], {
      cwd: workspaceRoot,
      encoding: "utf-8",
    });
    if (probe.status === 0) {
      return candidate;
    }
  }

  throw new Error(
    "Could not find a Python executable. Set PERSISTAG_PYTHON or create .venv."
  );
}

function loadOpenApiSchema(pythonExecutable) {
  const pythonSource = [
    "import json",
    "import sys",
    "from persistag.main import app",
    "json.dump(app.openapi(), sys.stdout)",
  ].join("\n");
  const result = spawnSync(pythonExecutable, ["-c", pythonSource], {
    cwd: workspaceRoot,
    encoding: "utf-8",
    maxBuffer: 20 * 1024 * 1024,
  });

  if (result.status !== 0) {
    throw new Error(
      `Failed to generate OpenAPI from Python.\nSTDOUT:\n${result.stdout}\nSTDERR:\n${result.stderr}`
    );
  }

  return JSON.parse(result.stdout);
}

function pascalCase(value) {
  return value
    .replace(/[^A-Za-z0-9]+/g, " ")
    .split(" ")
    .filter(Boolean)
    .map((part) => part[0].toUpperCase() + part.slice(1))
    .join("");
}

function literal(value) {
  return JSON.stringify(value);
}

function indent(text, depth = 1) {
  const prefix = "  ".repeat(depth);
  return text
    .split("\n")
    .map((line) => (line ? `${prefix}${line}` : line))
    .join("\n");
}

function createSchemaResolver(openapi) {
  function schemaToZod(schema) {
    if (!schema || Object.keys(schema).length === 0) {
      return "z.unknown()";
    }

    if (schema.$ref) {
      const refName = schema.$ref.split("/").at(-1);
      return `z.lazy(() => ${refName}Schema)`;
    }

    if (schema.enum) {
      if (schema.enum.length === 0) {
        return "z.never()";
      }
      if (schema.enum.every((item) => typeof item === "string")) {
        return `z.enum([${schema.enum.map(literal).join(", ")}])`;
      }
      return `z.union([${schema.enum.map((item) => `z.literal(${literal(item)})`).join(", ")}])`;
    }

    if (schema.anyOf) {
      const variants = schema.anyOf;
      if (variants.length === 2 && variants.some((variant) => variant.type === "null")) {
        const nonNull = variants.find((variant) => variant.type !== "null");
        return `${schemaToZod(nonNull)}.nullable()`;
      }
      return `z.union([${variants.map(schemaToZod).join(", ")}])`;
    }

    if (schema.oneOf) {
      return `z.union([${schema.oneOf.map(schemaToZod).join(", ")}])`;
    }

    if (schema.allOf) {
      return schema.allOf.map(schemaToZod).reduce((left, right) => `z.intersection(${left}, ${right})`);
    }

    if (schema.type === "array") {
      return `z.array(${schemaToZod(schema.items ?? {})})`;
    }

    if (schema.type === "object" || schema.properties || schema.additionalProperties) {
      const properties = schema.properties ?? {};
      const required = new Set(schema.required ?? []);
      const entries = Object.entries(properties).map(([name, propertySchema]) => {
        let propertyZod = schemaToZod(propertySchema);
        if (!required.has(name)) {
          propertyZod += ".optional()";
        }
        return `${JSON.stringify(name)}: ${propertyZod}`;
      });

      let objectSchema = `z.object({${entries.length ? `\n${indent(entries.join(",\n"))}\n` : ""}})`;

      if (schema.additionalProperties) {
        const catchall =
          schema.additionalProperties === true
            ? "z.unknown()"
            : schemaToZod(schema.additionalProperties);
        objectSchema += `.catchall(${catchall})`;
      }

      return objectSchema;
    }

    switch (schema.type) {
      case "string":
        return "z.string()";
      case "integer":
      case "number":
        return "z.number()";
      case "boolean":
        return "z.boolean()";
      case "null":
        return "z.null()";
      default:
        return "z.unknown()";
    }
  }

  function parametersToSchema(parameters, location) {
    const filtered = (parameters ?? []).filter((parameter) => parameter.in === location);
    const properties = {};
    const required = [];

    for (const parameter of filtered) {
      properties[parameter.name] = parameter.schema ?? {};
      if (parameter.required) {
        required.push(parameter.name);
      }
    }

    return {
      type: "object",
      properties,
      required,
    };
  }

  function operationResponseSchema(operation) {
    const responses = operation.responses ?? {};
    const successCode = Object.keys(responses)
      .filter((code) => /^2\d\d$/.test(code))
      .sort()[0];

    if (!successCode) {
      return {};
    }

    const response = responses[successCode] ?? {};
    const content = response.content ?? {};
    return (
      content["application/json"]?.schema ??
      content["application/problem+json"]?.schema ??
      {}
    );
  }

  function operationRequestBodySchema(operation) {
    const content = operation.requestBody?.content ?? {};
    return (
      content["application/json"]?.schema ??
      content["application/x-www-form-urlencoded"]?.schema ??
      null
    );
  }

  return {
    schemaToZod,
    parametersToSchema,
    operationRequestBodySchema,
    operationResponseSchema,
  };
}

function generateTypesFile(openapi) {
  const resolver = createSchemaResolver(openapi);
  const componentSchemas = openapi.components?.schemas ?? {};

  const lines = [];
  lines.push("// This file is auto-generated by scripts/generate-api-contracts.mjs.");
  lines.push("// Do not edit by hand. Python/FastAPI OpenAPI is the source of truth.");
  lines.push('import { z } from "zod";');
  lines.push("");
  lines.push(`export const OpenApiVersion = ${literal(openapi.openapi)};`);
  lines.push("");

  for (const [name, schema] of Object.entries(componentSchemas)) {
    lines.push(`export const ${name}Schema = ${resolver.schemaToZod(schema)};`);
    lines.push(`export type ${name} = z.infer<typeof ${name}Schema>;`);
    lines.push("");
  }

  const operationEntries = [];

  for (const [routePath, methods] of Object.entries(openapi.paths ?? {})) {
    for (const [method, operation] of Object.entries(methods)) {
      const operationId = operation.operationId;
      const exportedBase = pascalCase(operationId);
      const querySchema = resolver.parametersToSchema(operation.parameters, "query");
      const pathSchema = resolver.parametersToSchema(operation.parameters, "path");
      const bodySchema = resolver.operationRequestBodySchema(operation);
      const responseSchema = resolver.operationResponseSchema(operation);

      operationEntries.push(
        `  ${operationId}: { method: ${literal(method.toUpperCase())}, path: ${literal(routePath)} }`
      );

      lines.push(`export const ${exportedBase}PathParamsSchema = ${resolver.schemaToZod(pathSchema)};`);
      lines.push(`export type ${exportedBase}PathParams = z.infer<typeof ${exportedBase}PathParamsSchema>;`);
      lines.push(`export const ${exportedBase}QuerySchema = ${resolver.schemaToZod(querySchema)};`);
      lines.push(`export type ${exportedBase}Query = z.infer<typeof ${exportedBase}QuerySchema>;`);

      if (bodySchema) {
        lines.push(`export const ${exportedBase}RequestBodySchema = ${resolver.schemaToZod(bodySchema)};`);
        lines.push(`export type ${exportedBase}RequestBody = z.infer<typeof ${exportedBase}RequestBodySchema>;`);
      } else {
        lines.push(`export type ${exportedBase}RequestBody = undefined;`);
      }

      lines.push(`export const ${exportedBase}ResponseSchema = ${resolver.schemaToZod(responseSchema)};`);
      lines.push(`export type ${exportedBase}Response = z.infer<typeof ${exportedBase}ResponseSchema>;`);
      lines.push("");
    }
  }

  lines.push("export const operations = {");
  lines.push(operationEntries.join(",\n"));
  lines.push("} as const;");
  lines.push("");
  lines.push("export type OperationId = keyof typeof operations;");
  lines.push("");

  return `${lines.join("\n")}\n`;
}

function main() {
  const suppliedSchemaPath = process.env.PERSISTAG_OPENAPI_JSON_PATH;
  const openapi = suppliedSchemaPath
    ? JSON.parse(readFileSync(path.resolve(workspaceRoot, suppliedSchemaPath), "utf-8"))
    : loadOpenApiSchema(findPythonExecutable());
  const generated = generateTypesFile(openapi);

  if (checkMode) {
    const existing = existsSync(outputPath) ? readFileSync(outputPath, "utf-8") : "";
    if (existing !== generated) {
      console.error("Generated API contract files are out of date.");
      process.exit(1);
    }
    console.log("API contracts are up to date.");
    return;
  }

  mkdirSync(path.dirname(outputPath), { recursive: true });
  writeFileSync(outputPath, generated, "utf-8");
  console.log(`Generated ${path.relative(workspaceRoot, outputPath)}`);
}

main();
