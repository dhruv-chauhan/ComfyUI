targetScope = 'resourceGroup'

param location string = resourceGroup().location
param environmentName string
param registryName string
param storageName string
param studioName string = 'comfyui-dev'
param studioAudience string
param apiClientId string
param codexClientId string
param claudeClientId string
param transferClientId string
param adminClientId string
param ownerId string
param memberNames object = {}
param creatorIds string = ''
param image string = ''

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}
resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageName
}
resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}
resource history 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'mcp-workflow-history'
  properties: { publicAccess: 'None' }
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-comfyui-mcp'
  location: location
}
resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, 'pull')
  scope: registry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
resource versions 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(history.id, identity.id, 'history')
  scope: history
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}
var domain = environment.properties.defaultDomain
resource mcp 'Microsoft.App/containerApps@2024-03-01' = if (!empty(image)) {
  name: 'comfyui-mcp'
  location: location
  dependsOn: [pull, versions]
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: environment.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8000, transport: 'auto', allowInsecure: false }
      registries: [{ server: registry.properties.loginServer, identity: identity.id }]
    }
    template: {
      volumes: [{name: 'studio', storageType: 'AzureFile', storageName: 'comfyui-data'}]
      scale: { minReplicas: 1, maxReplicas: 1 }
      containers: [{
        name: 'mcp'
        image: image
        volumeMounts: [
          {volumeName: 'studio', mountPath: '/media/input', subPath: 'input'}
          {volumeName: 'studio', mountPath: '/media/output', subPath: 'output'}
        ]
        resources: { cpu: json('0.25'), memory: '0.5Gi' }
        env: [
          { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
          { name: 'HISTORY_URL', value: '${storage.properties.primaryEndpoints.blob}${history.name}' }
          { name: 'STUDIO_URL', value: 'https://${studioName}.${domain}' }
          { name: 'STUDIO_AUDIENCE', value: studioAudience }
          { name: 'MCP_HOST', value: 'comfyui-mcp.${domain}' }
          { name: 'TENANT_ID', value: tenant().tenantId }
          { name: 'API_ID', value: apiClientId }
          { name: 'CLIENT_IDS', value: '${codexClientId},${claudeClientId}' }
          { name: 'TRANSFER_ID', value: transferClientId }
          { name: 'ADMIN_ID', value: adminClientId }
          { name: 'OWNER_ID', value: ownerId }
          { name: 'MEMBER_NAMES', value: string(memberNames) }
          { name: 'CREATOR_IDS', value: creatorIds }
        ]
        probes: [{
          type: 'Readiness'
          httpGet: { path: '/.well-known/oauth-protected-resource', port: 8000 }
          periodSeconds: 10
        }]
      }]
    }
  }
}
