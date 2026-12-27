// Renovate's settings for every repository. A repository needs no file of its
// own; anything particular to one is a rule below.
const path = require("node:path");

const repositories = [
  "askama-analyzer",
  "askama-datastar",
  "askama-gettext",
  "askamastar",
  "bash-ls-rs",
  "blit",
  "blit-workflows",
  "bpp-sun",
  "brinery",
  "caldav-cli",
  "dither",
  "fastmail-cli",
  "gentlemen",
  "groglog",
  "halfsour",
  "jaritanet",
  "jarred",
  "koan",
  "koan-push-relay",
  "mainlynorfolk-mcp",
  "mariastew",
  "mcp-gateway",
  "metamuse",
  "muzamana",
  "nano-web",
  "photowalker",
  "piccalilli",
  "pkls",
  "radiosilence.dev",
  "repo-tools",
  "rickyisms",
  "rushey-sun",
  "sando",
  "sbr",
  "seanced",
  "sift",
  "silo",
  "slowhorses",
  "spoons-mcp",
  "tfl-mcp",
  "transmet",
  "tubele-rs",
  "tubele-solver",
  "watchwoman",
  "zed-askama",
].map((name) => `radiosilence/${name}`);

const own = ["/^askamastar/", "/^askama-/", "/^sando/", "/^koan-/"];
const compatible = [
  { matchCurrentVersion: "!/^0/", matchUpdateTypes: ["minor", "patch"], matchManagers: ["cargo"] },
  { matchCurrentVersion: "/^0/", matchUpdateTypes: ["patch"], matchManagers: ["cargo"] },
];
const weekly = ["before 9am on monday"];
const afterUpdate = path.join(__dirname, "after-update.sh");

module.exports = {
  platform: "github",
  repositories,
  onboarding: false,
  requireConfig: "ignored",
  binarySource: "global",
  platformCommit: "enabled",
  allowedCommands: [`^${afterUpdate} [\\w./-]+ [\\w./,-]*$`],

  extends: [":disableRateLimiting"],
  timezone: "Europe/London",
  enabledManagers: ["cargo", "github-actions", "npm", "dockerfile", "custom.regex"],
  customManagers: [
    {
      customType: "regex",
      managerFilePatterns: ["renovate/VERSION"],
      matchStrings: ["(?<currentValue>\\S+)"],
      depNameTemplate: "renovate",
      datasourceTemplate: "npm",
    },
  ],
  semanticCommits: "disabled",
  dependencyDashboard: false,
  prConcurrentLimit: 5,
  assignees: ["radiosilence"],

  // A malicious release is usually found within days. Security fixes skip this.
  minimumReleaseAge: "7 days",
  minimumReleaseAgePackageManagerSync: true,
  internalChecksFilter: "strict",
  osvVulnerabilityAlerts: true,

  // Renovate merges by itself, once every check has passed. GitHub's auto-merge
  // waits only for required checks, and many repositories have none.
  platformAutomerge: false,
  automergeStrategy: "squash",
  // It merges only while it runs. Bringing a branch up to date at each run would
  // start its checks again, and a repository that keeps moving would never merge.
  rebaseWhen: "conflicted",

  postUpgradeTasks: {
    commands: [`${afterUpdate} {{{branchName}}} {{#each upgrades}}{{{depName}}},{{/each}}`],
    fileFilters: ["changelog.d/unreleased/internal/*.md"],
    executionMode: "branch",
  },

  lockFileMaintenance: { enabled: true, automerge: true, schedule: weekly },
  packageRules: [
    ...compatible.map((match) => ({
      ...match,
      groupName: "compatible dependencies",
      automerge: true,
      schedule: weekly,
    })),
    {
      description: "The owner's crates move at once, breaking or not",
      matchPackageNames: own,
      groupName: "our crates",
      automerge: true,
      minimumReleaseAge: null,
      schedule: ["at any time"],
    },
    {
      description: "Pinned to a commit, so every commit to koan is an update",
      matchDepNames: ["koan-kit"],
      groupName: "koan-kit",
      automerge: true,
      minimumReleaseAge: null,
      schedule: weekly,
    },
    {
      description: "Pinned exactly: its display names are unstable API",
      matchRepositories: ["radiosilence/sando"],
      matchPackageNames: ["icu_locale"],
      enabled: false,
    },
    {
      description: "0.96's URI type refuses paths editors send, such as [id].pkl, and async-lsp is built on 0.95",
      matchRepositories: ["radiosilence/pkls", "radiosilence/askama-analyzer", "radiosilence/bash-ls-rs"],
      matchPackageNames: ["lsp-types"],
      enabled: false,
    },
    {
      description: "Vendored code comes from the same askama release, so a person moves both",
      matchRepositories: ["radiosilence/askama-analyzer", "radiosilence/zed-askama"],
      matchPackageNames: ["askama_parser", "askama_derive"],
      enabled: false,
    },
    {
      description: "Only where a rule below says so: Renovate cannot write aube-lock.yaml, and jaritanet has its own updater",
      matchManagers: ["npm", "dockerfile"],
      enabled: false,
    },
    {
      matchRepositories: ["radiosilence/seanced"],
      matchManagers: ["npm"],
      groupName: "deployment package",
      enabled: true,
      schedule: weekly,
    },
    {
      description: "A refresh would merge by itself",
      matchManagers: ["npm"],
      matchUpdateTypes: ["lockFileMaintenance"],
      enabled: false,
    },
    {
      description: "Pinned by digest, which has no release date to wait on",
      matchRepositories: ["radiosilence/seanced", "radiosilence/koan-push-relay", "radiosilence/metamuse"],
      matchManagers: ["dockerfile"],
      groupName: "container images",
      enabled: true,
      minimumReleaseAge: null,
      schedule: weekly,
    },
    {
      description: "A workflow can reach a repository's secrets, so a person merges",
      matchManagers: ["github-actions"],
      groupName: "actions",
      pinDigests: true,
      automerge: false,
      schedule: ["* 0-8 1 * *"],
    },
    {
      matchManagers: ["github-actions"],
      matchPackageNames: ["radiosilence/blit-workflows{/,}**"],
      groupName: "blit-workflows",
      automerge: true,
      minimumReleaseAge: null,
      schedule: ["at any time"],
    },
    {
      description: "jaritanet deploys from main; the other two are used by every repository",
      matchRepositories: [
        "radiosilence/jaritanet",
        "radiosilence/repo-tools",
        "radiosilence/blit-workflows",
      ],
      automerge: false,
      lockFileMaintenance: { automerge: false },
    },
  ],
};
