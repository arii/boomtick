import fs from 'fs';
import { IMPACT_CONFIG } from './impact-analysis.config';
import { logHeartbeat } from '../lib/heartbeat';
import {
  exec,
  getChangedFiles,
  buildReverseMap,
  findAffectedFiles,
  getDynamicRouteMapping,
  resolveAffectedUrls,
  generateReports,
  traceLayoutHierarchyUpward,
  type DependencyGraph,
  type ImpactReport
} from '../lib/impact-analysis-utils';

const SOURCE_DIRS = ['lib', 'mcp', 'scripts'];

async function main() {
  await logHeartbeat('Starting Deployment Impact Analysis');
  console.log('🚀 Running Deployment Impact Analysis...');

  try {
    if (!SOURCE_DIRS.some((dir) => fs.existsSync(dir))) {
      console.warn('⚠️ No "lib", "mcp", or "scripts" directory found. Skipping detailed impact analysis.');
      const changedFiles = getChangedFiles();
      const emptyReport: ImpactReport = {
        changedFiles,
        affectedPages: [],
        affectedDynamicImports: [],
        routes: [],
        visualReviewRequired: [],
        impactLevel: 'LOW'
      };
      generateReports(emptyReport, changedFiles, []);
      return;
    }

    const envChangedFiles = (process.env.CHANGED_FILES || '').split(',').filter(Boolean);
    const files = envChangedFiles.length > 0 ? envChangedFiles : getChangedFiles();

    if (files.length === 0) {
      console.log('✅ No changes detected. Generating empty report.');
      const emptyReport: ImpactReport = {
        changedFiles: [],
        affectedPages: [],
        affectedDynamicImports: [],
        routes: [],
        visualReviewRequired: [],
        impactLevel: 'LOW'
      };
      generateReports(emptyReport, [], []);
      return;
    }

    console.log(`\nFound ${files.length} changed files.`);

    // Find affected files in lib/, mcp/, and scripts/
    const sourceChanges = files.filter((f) =>
      SOURCE_DIRS.some((dir) => f.startsWith(`${dir}/`)),
    );

    if (sourceChanges.length === 0) {
      console.log('✅ No source code changes in lib/, mcp/, or scripts/. Generating code-only LOW impact report.');
      const emptyReport: ImpactReport = {
        changedFiles: files,
        affectedPages: [],
        affectedDynamicImports: [],
        routes: [],
        visualReviewRequired: [],
        impactLevel: 'LOW'
      };
      generateReports(emptyReport, files, []);
      return;
    }

    // Generate dependency graph
    await logHeartbeat('Generating dependency graph');
    console.log('📊 Generating dependency graph...');
    let graphJson: string;

    const depCruiseConfig = '.dependency-cruiser.config.mjs';
    const tsConfig = 'tsconfig.app.json';

    if (!fs.existsSync(depCruiseConfig) || !fs.existsSync(tsConfig)) {
      console.warn(`⚠️ Missing ${depCruiseConfig} or ${tsConfig}. Generating empty report.`);
      const emptyReport: ImpactReport = {
        changedFiles: files,
        affectedPages: [],
        affectedDynamicImports: [],
        routes: [],
        visualReviewRequired: [],
        impactLevel: 'LOW'
      };
      generateReports(emptyReport, [], []);
      return;
    }

    let depcruiseBin = 'depcruise';
    if (fs.existsSync('/workspace/node_modules/.bin/depcruise')) {
      depcruiseBin = '/workspace/node_modules/.bin/depcruise';
    } else if (fs.existsSync('node_modules/.bin/depcruise')) {
      depcruiseBin = 'node_modules/.bin/depcruise';
    } else {
      try {
        exec('command -v depcruise');
        depcruiseBin = 'depcruise';
      } catch {
        depcruiseBin = 'npx dependency-cruiser';
      }
    }

    let rawGraphOutput = exec(`${depcruiseBin} ${SOURCE_DIRS.filter((dir) => fs.existsSync(dir)).join(' ')} --config ${depCruiseConfig} --ts-config ${tsConfig} --output-type json`);
    const jsonStart = rawGraphOutput.indexOf('{');
    const jsonEnd = rawGraphOutput.lastIndexOf('}');
    if (jsonStart !== -1 && jsonEnd !== -1 && jsonEnd > jsonStart) {
      rawGraphOutput = rawGraphOutput.substring(jsonStart, jsonEnd + 1);
    }

    const graph: DependencyGraph = JSON.parse(rawGraphOutput);

    const reverseMap = buildReverseMap(graph);

    // Trace layout hierarchy upward from the point of change
    const { layoutTrace, sharedLayouts } = traceLayoutHierarchyUpward(sourceChanges, reverseMap);
    const finalSourceChanges = Array.from(new Set([...sourceChanges, ...sharedLayouts]));

    const allAffected = findAffectedFiles(finalSourceChanges, reverseMap, { includeDynamic: true });
    const staticAffected = findAffectedFiles(finalSourceChanges, reverseMap, { includeDynamic: false });

    // Resolve Dynamic Mapping and URLs
    const dynamicRouteMapping = getDynamicRouteMapping(graph);
    await logHeartbeat('Resolving affected URLs');
    const allUrls = resolveAffectedUrls(allAffected, files, dynamicRouteMapping, staticAffected);

    // Find all dynamic imports in the whole graph to identify dynamic boundaries
    const allDynamicImports = new Set<string>();
    graph.modules.forEach(m => m.dependencies.forEach(d => {
      if (d.dynamic && d.resolved) allDynamicImports.add(d.resolved);
    }));

    const affectedDynamicImportsSet = allAffected.filter(f => allDynamicImports.has(f)).sort();

    // Severity detection
    const getSeverity = (fList: string[]): 'HIGH' | 'MEDIUM' | 'LOW' => {
      for (const f of fList) if (IMPACT_CONFIG.HIGH_IMPACT_PATHS.some(p => f.startsWith(p))) return 'HIGH';
      for (const f of fList) if (IMPACT_CONFIG.MEDIUM_IMPACT_PATHS.some(p => f.startsWith(p))) return 'MEDIUM';
      return 'LOW';
    };
    const severity = getSeverity(files);

    const report: ImpactReport = {
      changedFiles: files,
      affectedPages: allAffected.filter(f => f.startsWith(IMPACT_CONFIG.PAGES_DIR) || Object.keys(dynamicRouteMapping).includes(f)),
      affectedDynamicImports: affectedDynamicImportsSet,
      routes: allUrls,
      visualReviewRequired: allUrls,
      impactLevel: severity,
      sharedLayouts,
      layoutTrace
    };

    // Human readable output
    console.log('\n' + '='.repeat(40));
    console.log('DEPLOYMENT IMPACT ANALYSIS');
    console.log('='.repeat(40));
    console.log(`\nIMPACT LEVEL: ${severity}`);
    console.log('\nCHANGED FILES:');
    files.forEach(f => console.log(`  - ${f}`));
    console.log('\nVISUAL REVIEW REQUIRED:');
    if (allUrls.length > 0) {
      allUrls.forEach(url => console.log(`  - ${url}`));
    } else {
      console.log('  None detected (code-only changes)');
    }
    console.log('\n' + '='.repeat(40));

    generateReports(report, files, affectedDynamicImportsSet);
    await logHeartbeat('Impact Analysis Complete');
  } catch (error: unknown) {
    const err = error as Error;
    console.error(`❌ Error during impact analysis: ${err.message}`);
    process.exit(1);
  }
}

main().catch(console.error);
