import { ASSET_LIST, BACKUP, ENDPOINT_PROTECTION, ENTRA, FIREWALLS, INTUNE, M365, NETWORK, NINJAONE, STORAGE, TINTRI_PAGE, TREND, VMWARE, VULNERABILITIES } from "./configs";
import { DomainPage } from "./DomainPage";

export { IosDevices, WindowsDevices } from "./DevicePages";
export { RecordDetail } from "./RecordDetail";
export { SecurityCoverage, SecurityOverview } from "./SecurityPages";

export const VmwarePage = () => <DomainPage config={VMWARE} />;
export const BackupPage = () => <DomainPage config={BACKUP} />;
export const StoragePage = () => <DomainPage config={STORAGE} />;
export const TintriPage = () => <DomainPage config={TINTRI_PAGE} />;
export const NetworkPage = () => <DomainPage config={NETWORK} />;
export const FirewallsPage = () => <DomainPage config={FIREWALLS} />;
export const TrendPage = () => <DomainPage config={TREND} />;
export const EndpointProtectionPage = () => <DomainPage config={ENDPOINT_PROTECTION} />;
export const VulnerabilitiesPage = () => <DomainPage config={VULNERABILITIES} />;
export const IntunePage = () => <DomainPage config={INTUNE} />;
export const EntraPage = () => <DomainPage config={ENTRA} />;
export const M365Page = () => <DomainPage config={M365} />;
export const NinjaOnePage = () => <DomainPage config={NINJAONE} />;
export const AssetListPage = () => <DomainPage config={ASSET_LIST} />;
