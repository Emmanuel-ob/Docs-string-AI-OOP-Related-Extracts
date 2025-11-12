import asyncio
import json
import os
import re
from pathlib import Path
from typing import IO, Any, TypedDict

import aioboto3
import aiofiles
import boto3
import fsspec
from botocore.client import BaseClient

from gqa.concurrency import asyncio_gather_max_c
from gqa.config import Config
from gqa.logger import get_logger

log = get_logger(__name__)


# TYPES


class S3Config(TypedDict):
    key: str
    secret: str
    client_kwargs: dict[str, str]
    token: str | None  # Optional session token


# CONSTANTS

S3_CONFIG: S3Config = {
    "key": Config.AWS_ACCESS_KEY or "",
    "secret": Config.AWS_SECRET_KEY or "",
    "client_kwargs": {"region_name": Config.AWS_REGION or ""},
    "token": None,
}

S3_URI_PATTERN = re.compile(r"^s3://")
FILEPATH_SUFFIX_PATTERN = re.compile(r"[^/]+\.[^/]+$")

# HELPERS


def is_s3_uri(uri: str) -> bool:
    """
    Check if the given URI is an S3 URI.
    Note: This is a heuristic check, and may not be 100% accurate.

    Args:
        uri (str): The URI to check.
    Returns:
        bool: True if the URI is an S3 URI, False otherwise.
    """
    return uri.startswith("s3:")


def get_s3_path_parent(s3_path: str) -> str:
    """
    Get the parent folder path from the given S3 file or folder path.
    Note: This is a heuristic method, and may not be 100% accurate.

    Args:
        s3_path (str): The S3 file or folder path.
    Returns:
        str: The parent folder path.
    """
    return s3_path.rsplit("/", 1)[0]  # FIXME unreliable method


def get_s3_file_name(s3_file_path: str, check: bool = True) -> str:
    """
    Get the file name from the given S3 file path.
    Note: This is a heuristic method, and may not be 100% accurate.

    Args:
        s3_file_path (str): The S3 file path.
        check (bool): Whether to check if the file path has a filename with suffix.
    Returns:
        str: The file name.
    """
    if check and not FILEPATH_SUFFIX_PATTERN.search(s3_file_path):
        log.warning(f"S3 file path {s3_file_path} does not have a filename with suffix")
    return s3_file_path.rsplit("/", 1)[-1]  # FIXME unreliable method


def remove_s3_prefix(path_str: str, prefix: str = "/"):
    """
    Remove the s3 prefix from the given path string (if present).

    Args:
        path_str (str): The path string.
        prefix (str): The prefix to remove.
    Returns:
        str: The path string with the s3 prefix removed.
    """
    return re.sub(S3_URI_PATTERN, prefix, path_str)


def add_s3_prefix(path_str: str):
    """
    Add the s3 prefix to the given path string (if not already there).

    Args:
        path_str (str): The path string.
    Returns:
        str: The path string with the s3 prefix added.
    """
    if is_s3_uri(path_str):
        return path_str
    return f"s3://{path_str.lstrip('/')}"


def maybe_reconstruct_s3_path(s3_file_path: str) -> str:
    """
    Reconstruct the full S3 path from the given file path if it doesn't already
    match the expected s3://<bucket>/<path> format.

    Note: Only call this if the protocol is confirmed to be s3

    Args:
        s3_file_path (str): The S3 file path.

    Returns:
        str: The S3 file path.
    """
    if not s3_file_path.startswith("s3://"):
        # Handle s3fs potentially not returning full S3 URI from glob
        # This might need refinement based on specific s3fs version/behavior
        # bucket = source_uri.split('/')[2]
        s3_file_path = f"s3://{s3_file_path.lstrip('/')}"
        log.debug(f"Reconstructed S3 path: {s3_file_path}")
    return s3_file_path


# SERVICES


# TODO consolidate these three functions
# and maybe with the s3 parts of date_folders.py and files.py
async def aread_single_json_file_from_s3(
    folder_path: str, glob_pattern: str
) -> tuple[Any, str, fsspec.AbstractFileSystem, bytes]:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        read_single_json_file_from_s3,
        folder_path,
        glob_pattern,
    )


def read_single_json_file_from_s3(
    folder_path: str,
    glob_pattern: str,
) -> tuple[Any, str, fsspec.AbstractFileSystem, bytes]:
    """
    Read a single JSON file from S3 using fsspec by searching in a folder with a
    wildcard.

    Args:
        folder_path (str): The S3 path to the directory containing the JSON file
            (with or without the s3:// prefix).
        glob_pattern (str): The glob pattern to match the JSON file.
    Returns:
        tuple: A tuple containing the loaded JSON data, the full path to the file,
            the fsspec filesystem object and the file bytes
    Raises:
        ValueError: If no files or multiple files matching the glob pattern are found."""
    fs = fsspec.filesystem("s3", **S3_CONFIG)

    _folder_path = remove_s3_prefix(folder_path, prefix="")
    files = fs.glob(f"{_folder_path.rstrip('/')}/{glob_pattern}")

    if len(files) == 0:
        msg = f"No files matching '{glob_pattern}' in '{_folder_path}'"
        raise ValueError(msg)
    if len(files) > 1:
        raise ValueError(
            f"Multiple files matching '{glob_pattern}' in '{_folder_path}'"
        )

    full_file_path = add_s3_prefix(files[0])
    file_contents: str
    file_bytes: bytes
    try:
        with fs.open(full_file_path, "rb") as f:
            file_bytes = f.read()
            file_contents = file_bytes.decode("utf8")  # FIXME why decode?

    except Exception as e:
        log.error(f"failed to read s3 file {full_file_path}")
        raise e

    return json.loads(file_contents), full_file_path, fs, file_bytes


def read_json_full_file_path(file_path: str) -> Any:
    """
    Read a JSON file from S3 using fsspec, using the specific filepath.

    Args:
        file_path (str): The full S3 path to the JSON file.

    Returns:
        The loaded JSON data.

    Raises:
        ValueError: If no files or multiple files matching the glob pattern are found.
    """
    fs = fsspec.filesystem("s3", **S3_CONFIG)

    files = fs.glob(file_path)  # FIXME why glob then read rather than just read?
    if len(files) == 0:
        msg = f"No files matching '{file_path}' in the s3 bucket"
        raise ValueError(msg)

    full_file_path = add_s3_prefix(files[0])
    file_contents: str
    try:
        with fs.open(full_file_path, "rb") as f:
            file_contents = f.read().decode("utf8")
    except Exception:
        log.error(f"failed to read s3 file {full_file_path}")
        raise

    return json.loads(file_contents)


def read_latest_file_bytes(
    folder_path: str, glob_pattern: str, s3_config: S3Config | None = None
) -> IO[bytes]:
    """
    Read the latest file from S3 using fsspec, by searching in a folder using a
    wildcard.

    Args:
        folder_path (str): The S3 path to the directory containing the file.
        glob_pattern (str): The glob pattern to match the file.

    Returns:
        IO[bytes]: The file data as bytes.

    Raises:
        ValueError: If no files or multiple files matching the glob pattern are found.
    """
    fs = fsspec.filesystem("s3", **(s3_config or S3_CONFIG))

    files = fs.glob(f"{folder_path.rstrip('/')}/{glob_pattern}")
    if len(files) == 0:
        msg = f"No files matching '{glob_pattern}' in '{folder_path}'"
        raise ValueError(msg)
    if len(files) > 1:
        raise ValueError(f"Multiple files matching '{glob_pattern}' in '{folder_path}'")

    full_docx_path = add_s3_prefix(files[0])
    file_contents: IO[bytes]
    try:
        with fs.open(full_docx_path, "rb") as f:
            file_contents = f.read()
    except Exception:
        log.error(f"failed to read s3 file {full_docx_path}")
        raise ValueError(f"failed to read s3 file {full_docx_path}")

    return file_contents


async def aread_latest_file_bytes(folder_path: str, glob_pattern: str) -> IO[bytes]:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        read_latest_file_bytes,
        folder_path,
        glob_pattern,
    )


async def download_object(
    s3_client: BaseClient,
    bucket: str,
    key: str,
    dest_folder: str,
    semaphore: asyncio.Semaphore,
):
    """
    Download a single S3 object and save it under dest_folder/key.
    Uses a semaphore to limit concurrent downloads.
    """
    async with semaphore:
        filename = get_s3_file_name(key, check=False)

        local_folder_path = Path(dest_folder).resolve()
        local_folder_path.mkdir(parents=True, exist_ok=True)
        local_path = local_folder_path / filename

        log.debug(f"Downloading {key} from {bucket} to {local_folder_path}")

        # Fetch the object
        resp = await s3_client.get_object(Bucket=bucket, Key=key)
        body = await resp["Body"].read()  # type: ignore

        # Write to file
        with open(local_path.as_posix(), "wb") as f:
            f.write(body)

        print(f"Downloaded {key} → {local_path}")
        return local_path.as_posix()  # Return the local file path


def download_object_sync(
    bucket: str,
    key: str,
    dest_folder: str,
):
    """
    Download a single S3 object and save it under dest_folder/key.

    """

    s3_client = boto3.client(
        "s3",
        aws_access_key_id=Config.AWS_ACCESS_KEY or Config.LAMBDA_AWS_KEY,
        aws_secret_access_key=Config.AWS_SECRET_KEY or Config.LAMBDA_AWS_SECRET,
        region_name=Config.AWS_REGION or Config.LAMBDA_AWS_REGION,
    )
    local_path = os.path.join(
        os.path.abspath(dest_folder), key
    )  # preserves S3 key structure
    os.makedirs(os.path.dirname(local_path), exist_ok=True)  # ensure parent dirs exist
    s3_client.download_file(bucket, key, local_path)

    print(f"Downloaded {key} → {local_path}")
    return Path(local_path)  # Return the local file path


async def download_file_from_s3(
    bucket_name: str,
    key: str,
    dest_folder: str,
):
    """
    Download a single file from S3 to a local folder.
    Args:
        bucket_name (str): The name of the S3 bucket.
        key (str): The S3 key of the file to download.
        dest_folder (str): The local folder to save the downloaded file.
    """
    log.debug(f"download_file_from_s3 {bucket_name=} {key=} {dest_folder=}")

    async with get_aioboto3_client() as s3:  # type: ignore
        return await download_object(
            s3,
            bucket_name,
            key,
            dest_folder,
            asyncio.Semaphore(1),
        )


def get_s3_client():
    """
    Get a boto3 S3 client using the configured AWS credentials."""
    return aioboto3.Session().client(
        "s3",
        aws_access_key_id=Config.AWS_ACCESS_KEY,
        aws_secret_access_key=Config.AWS_SECRET_KEY,
        region_name=Config.AWS_REGION,
    )


async def download_all_from_bucket(
    bucket_name: str,
    prefix: str,
    dest_folder: str,
    max_concurrency: int = Config.S3_DOWNLOAD_CONCURRENCY,
):
    """
    List all keys in the bucket (paginated) and download them with limited concurrency.
    """
    log.debug(f"download_all_from_bucket {bucket_name=} {prefix=} {dest_folder=}")

    # TODO: confirm the potential of using async and fsspec so all S3 access is consistent
    semaphore = asyncio.Semaphore(max_concurrency)

    async with aioboto3.Session().client(
        "s3",
        aws_access_key_id=Config.AWS_ACCESS_KEY,
        aws_secret_access_key=Config.AWS_SECRET_KEY,
        region_name=Config.AWS_REGION,
    ) as s3:  # type: ignore
        paginator = s3.get_paginator("list_objects_v2")
        download_tasks = []

        async for page in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = str(obj["Key"])  # type: ignore
                if key.lower().endswith(".pkl"):
                    # schedule a download task
                    task = asyncio.create_task(
                        download_object(s3, bucket_name, key, dest_folder, semaphore)
                    )
                    download_tasks.append(task)

        # wait for all downloads to finish
        await asyncio.gather(*download_tasks, return_exceptions=True)

        # delete subgraphs pkl files
        await delete_all_objects_from_s3_sub_folder(
            bucket_name=bucket_name, prefix=prefix
        )

    # await fs_session.close()
    return


# TODO add typing on return
def get_aioboto3_client(resource: str = "s3"):
    return aioboto3.Session().client(
        resource,
        aws_access_key_id=Config.AWS_ACCESS_KEY,
        aws_secret_access_key=Config.AWS_SECRET_KEY,
        region_name=Config.AWS_REGION,
    )


async def upload_files_to_s3_from_local_path(
    file_paths: list[str],
    bucket_name: str,
    sub_folder: str = "temp",
    max_concurrency: int = 10,
):
    """
    Upload multiple files to S3 from local paths.
    Args:
        file_paths (list[str]): List of local file paths to upload.
        bucket_name (str): Name of the S3 bucket.
    """

    async def upload_file(s3_client: BaseClient, folder: str, local_path: str):
        filename = local_path.rsplit("/", 1)[-1]
        s3_key = f"{folder}/{filename}"

        try:
            async with aiofiles.open(local_path, "rb") as f:
                content = await f.read()

            await s3_client.put_object(Bucket=bucket_name, Key=s3_key, Body=content)
            log.debug(f"Uploaded: s3://{bucket_name}/{s3_key}")

        except Exception as e:
            log.error(f"Error with {filename}: {e}")

    async with get_aioboto3_client() as s3:  # type: ignore
        tasks = [upload_file(s3, sub_folder, local_path) for local_path in file_paths]
        await asyncio_gather_max_c(tasks, max_concurrency=max_concurrency)

        s3_files = [
            f"s3://{bucket_name}/{sub_folder}/{Path(file_path).name}"
            for file_path in file_paths
        ]

        log.info(f"Uploaded {len(s3_files)} files to S3")
        log.debug(f"{s3_files}")

        return s3_files


async def delete_all_objects_from_s3_sub_folder(
    bucket_name: str,
    prefix: str = "temp/",
):
    """
    Delete all files from s3 folder
    """
    if "/" not in prefix:
        raise ValueError(
            f"delete_all_objects_from_s3_sub_folder without subfolder prefix: {prefix}"
        )

    async with get_aioboto3_client() as s3:  # type: ignore
        try:
            paginator = s3.get_paginator("list_objects_v2")

            async for result in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
                contents: list[dict[str, Any]] = result.get("Contents", [])

                if not contents:
                    log.warning(f"No files found with prefix {prefix}")
                    continue

                response = await s3.delete_objects(
                    Bucket=bucket_name,
                    Delete={"Objects": [{"Key": obj["Key"]} for obj in contents]},
                )

                deleted: list[dict[str, Any]] = response.get("Deleted", [])
                for obj in deleted:
                    log.debug(f"Deleted: {obj['Key']}")

        except Exception as e:
            log.error(f"Error while deleting s3 files: {e}")
            return False

    return True
