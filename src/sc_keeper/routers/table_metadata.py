from fastapi import (
    APIRouter,
    Depends,
)
from sc_crawler.tables import Server
from sqlmodel import Session

from ..database import get_db
from ..references import ServerTableMetaData

router = APIRouter()


def _get_category(server_column_name: str) -> str:
    if server_column_name not in Server.get_columns()["all"]:
        raise KeyError("Unknown Server column name.")
    if server_column_name in [
        "vendor_id",
        "server_id",
        "name",
        "api_reference",
        "display_name",
        "description",
        "family",
        "series",
        "status",
        "observed_at",
        "hw_virt",
        "average_time_to_start",
        "api_reference_object",
        "retirement_date",
    ]:
        return "meta"
    if server_column_name in [
        "vcpus",
        "hypervisor",
        "ecpus",
        "scalability",
    ] or server_column_name.startswith("cpu"):
        return "cpu"
    if server_column_name.startswith("memory"):
        return "memory"
    if server_column_name.startswith("accelerator"):
        return "gpu"
    if server_column_name.startswith("storage") or server_column_name in (
        "compatible_storage_ids",
        "bootable_storage_ids",
    ):
        return "storage"
    if (
        server_column_name.endswith("_traffic")
        or server_column_name.startswith("network")
        or server_column_name == "ipv4"
    ):
        return "network"
    raise ValueError(f"No category mapping for Server column: {server_column_name}")


def _get_name(server_column_name: str) -> str:
    # special cases
    mapping = {
        "vcpus": "vCPUs",
        "cpus": "CPUs",
        "ecpus": "Effective CPU Cores",
        "hw_virt": "Hardware Virtualization",
        "memory_amount_actual": "Measured Memory Amount",
        # included in the price of the server, not a limit
        "ipv4": "Included IPv4 Addresses",
        "inbound_traffic": "Included Inbound Traffic",
        "outbound_traffic": "Included Outbound Traffic",
    }
    if server_column_name in mapping:
        return mapping[server_column_name]
    name = server_column_name.replace("_", " ").title()
    name = name.replace(" Id", " ID")
    name = name.replace("Api ", "API ")
    name = name.replace("Cpu ", "CPU ")
    name = name.replace(" Ecc", " ECC")
    name = name.replace(" Ids", " IDs")
    name = name.replace(" Iops", " IOPS")
    return name


def _get_unit(server_column_name: str) -> str:
    mapping = {
        "cpu_speed": "GHz",
        "cpu_l1d_cache": "KiB",
        "cpu_l1d_cache_total": "KiB",
        "cpu_l1i_cache": "KiB",
        "cpu_l1i_cache_total": "KiB",
        "cpu_l2_cache": "KiB",
        "cpu_l2_cache_total": "KiB",
        "cpu_l3_cache": "KiB",
        "cpu_l3_cache_total": "KiB",
        "memory_amount": "MiB",
        "memory_amount_actual": "MiB",
        "memory_speed": "MHz",
        "accelerator_memory_min": "MiB",
        "accelerator_memory_total": "MiB",
        "storage_size": "GB",
        "storage_read_iops_max": "IOPS",
        "storage_write_iops_max": "IOPS",
        "storage_read_throughput_max": "MB/s",
        "storage_write_throughput_max": "MB/s",
        "network_speed_baseline": "Gbps",
        "network_speed_max": "Gbps",
        "network_storage_speed_baseline": "Gbps",
        "network_storage_speed_max": "Gbps",
        "inbound_traffic": "GB/month",
        "outbound_traffic": "GB/month",
        "scalability": "%",
        "average_time_to_start": "seconds",
    }
    if server_column_name in mapping:
        return mapping[server_column_name]
    return None


@router.get("/table/server/meta", tags=["Table Metadata"])
def table_metadata_server(db: Session = Depends(get_db)) -> ServerTableMetaData:
    """Server table and column names and comments."""
    table = {
        "name": Server.get_table_name(),
        "description": Server.__doc__.splitlines()[0],
    }
    fields = [
        {
            "id": k,
            "name": _get_name(k),
            "description": v.description,
            "category": _get_category(k),
            "unit": _get_unit(k),
        }
        for k, v in Server.model_fields.items()
    ]
    return {"table": table, "fields": fields}
