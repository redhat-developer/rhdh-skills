# RHDH Version Compatibility Matrix

<overview>
This reference provides the complete version compatibility information for RHDH dynamic plugins.
</overview>

## Version Summary

| RHDH Version | Backstage Version | create-app Version | Status |
|--------------|-------------------|-------------------|--------|
| next         | 1.57.1            | 0.9.4             | Pre-release |
| 2.1          | 1.54.9            | 0.9.1             | Current |
| 1.10         | 1.49.4            | 0.8.1             | Supported |
| 1.9          | 1.45.3            | 0.7.6             | Legacy |
| 1.8          | 1.42.5            | 0.7.3             | Legacy |
| 1.7          | 1.39.1            | 0.6.2             | Legacy |
| 1.6          | 1.36.1            | 0.5.25            | Legacy |

2.1 is the current release. 1.10 is in maintenance support. 1.9 and older are
end-of-life: Red Hat ends maintenance support when the second superseding minor
ships, so 1.9 left support when 2.1 went GA.

## RHDH next (Pre-release)

Based on [Backstage 1.57.1](https://backstage.io/docs/releases/v1.57.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.9.4
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.10.3` |
| `@backstage/config` | `1.3.11` |
| `@backstage/core-app-api` | `1.20.7` |
| `@backstage/core-components` | `0.18.16` |
| `@backstage/core-plugin-api` | `1.13.0` |
| `@backstage/integration-react` | `1.3.0` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.9.0` |
| `@backstage/backend-defaults` | `0.19.0` |
| `@backstage/backend-dynamic-feature-service` | `0.8.9` |
| `@backstage/backend-plugin-api` | `1.12.0` |
| `@backstage/catalog-model` | `1.10.3` |
| `@backstage/cli-node` | `0.3.6` |
| `@backstage/config` | `1.3.11` |
| `@backstage/config-loader` | `1.11.5` |

## RHDH 2.1

Based on [Backstage 1.54.9](https://backstage.io/docs/releases/v1.54.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.9.1
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.10.0` |
| `@backstage/config` | `1.3.8` |
| `@backstage/core-app-api` | `1.20.4` |
| `@backstage/core-components` | `0.18.13` |
| `@backstage/core-plugin-api` | `1.12.9` |
| `@backstage/integration-react` | `1.2.21` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.7.3` |
| `@backstage/backend-defaults` | `0.17.8` |
| `@backstage/backend-dynamic-feature-service` | `0.8.6` |
| `@backstage/backend-plugin-api` | `1.10.0` |
| `@backstage/catalog-model` | `1.10.0` |
| `@backstage/cli-node` | `0.3.4` |
| `@backstage/config` | `1.3.8` |
| `@backstage/config-loader` | `1.11.2` |

## RHDH 1.10

Based on [Backstage 1.49.4](https://backstage.io/docs/releases/v1.49.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.8.1
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.7.7` |
| `@backstage/config` | `1.3.6` |
| `@backstage/core-app-api` | `1.19.6` |
| `@backstage/core-components` | `0.18.8` |
| `@backstage/core-plugin-api` | `1.12.4` |
| `@backstage/integration-react` | `1.2.16` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.6.0` |
| `@backstage/backend-defaults` | `0.16.1` |
| `@backstage/backend-dynamic-feature-service` | `0.8.0` |
| `@backstage/backend-plugin-api` | `1.8.0` |
| `@backstage/catalog-model` | `1.7.7` |
| `@backstage/cli-node` | `0.3.0` |
| `@backstage/config` | `1.3.6` |
| `@backstage/config-loader` | `1.10.9` |

## RHDH 1.9

Based on [Backstage 1.45.3](https://backstage.io/docs/releases/v1.45.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.7.6
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.7.6` |
| `@backstage/config` | `1.3.6` |
| `@backstage/core-app-api` | `1.19.2` |
| `@backstage/core-components` | `0.18.3` |
| `@backstage/core-plugin-api` | `1.12.0` |
| `@backstage/integration-react` | `1.2.12` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.3.0` |
| `@backstage/backend-defaults` | `0.13.1` |
| `@backstage/backend-dynamic-feature-service` | `0.7.6` |
| `@backstage/backend-plugin-api` | `1.5.0` |
| `@backstage/catalog-model` | `1.7.6` |
| `@backstage/cli-node` | `0.2.15` |
| `@backstage/config` | `1.3.6` |
| `@backstage/config-loader` | `1.10.6` |

## RHDH 1.8

Based on [Backstage 1.42.5](https://backstage.io/docs/releases/v1.42.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.7.3
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.7.5` |
| `@backstage/config` | `1.3.3` |
| `@backstage/core-app-api` | `1.18.0` |
| `@backstage/core-components` | `0.17.5` |
| `@backstage/core-plugin-api` | `1.10.9` |
| `@backstage/integration-react` | `1.2.9` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.2.6` |
| `@backstage/backend-defaults` | `0.12.0` |
| `@backstage/backend-dynamic-feature-service` | `0.7.3` |
| `@backstage/backend-plugin-api` | `1.4.2` |
| `@backstage/catalog-model` | `1.7.5` |
| `@backstage/cli-node` | `0.2.14` |
| `@backstage/config` | `1.3.3` |
| `@backstage/config-loader` | `1.10.2` |

## RHDH 1.7

Based on [Backstage 1.39.1](https://backstage.io/docs/releases/v1.39.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.6.2
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.7.4` |
| `@backstage/config` | `1.3.2` |
| `@backstage/core-app-api` | `1.17.0` |
| `@backstage/core-components` | `0.17.2` |
| `@backstage/core-plugin-api` | `1.10.7` |
| `@backstage/integration-react` | `1.2.7` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.2.3` |
| `@backstage/backend-defaults` | `0.10.0` |
| `@backstage/backend-dynamic-feature-service` | `0.7.0` |
| `@backstage/backend-plugin-api` | `1.3.1` |
| `@backstage/catalog-model` | `1.7.4` |
| `@backstage/cli-node` | `0.2.13` |
| `@backstage/config` | `1.3.2` |
| `@backstage/config-loader` | `1.10.1` |

## RHDH 1.6

Based on [Backstage 1.36.1](https://backstage.io/docs/releases/v1.36.0)

Bootstrap command:

```bash
npx @backstage/create-app@0.5.25
```

### Frontend Packages

| Package | Version |
|---------|---------|
| `@backstage/catalog-model` | `1.7.3` |
| `@backstage/config` | `1.3.2` |
| `@backstage/core-app-api` | `1.15.5` |
| `@backstage/core-components` | `0.16.4` |
| `@backstage/core-plugin-api` | `1.10.4` |
| `@backstage/integration-react` | `1.2.4` |

### Backend Packages

| Package | Version |
|---------|---------|
| `@backstage/backend-app-api` | `1.2.0` |
| `@backstage/backend-defaults` | `0.8.1` |
| `@backstage/backend-dynamic-feature-service` | `0.6.0` |
| `@backstage/backend-plugin-api` | `1.2.0` |
| `@backstage/catalog-model` | `1.7.3` |
| `@backstage/cli-node` | `0.2.13` |
| `@backstage/config` | `1.3.2` |
| `@backstage/config-loader` | `1.9.6` |

## Checking Package Versions

To check versions for packages not listed above:

### Frontend packages

Check the [`package.json`](https://github.com/redhat-developer/rhdh/blob/main/packages/app/package.json) in the `app` package.

### Backend packages

Check the [`package.json`](https://github.com/redhat-developer/rhdh/blob/main/packages/backend/package.json) in the `backend` package.

For specific RHDH versions, switch to the appropriate branch (e.g., `release-2.1`).

## CLI Version Compatibility

The `@red-hat-developer-hub/cli` version should match the target RHDH version:

```bash
# Always use the latest compatible version
npx @red-hat-developer-hub/cli@latest plugin export
```

Check the [Version Matrix](https://github.com/redhat-developer/rhdh/blob/main/docs/dynamic-plugins/versions.md) for specific CLI versions if needed.
