# File upload virus scanning utilities
"""
File scanning utilities for virus/malware detection on uploaded files.

Supports multiple scanning backends:
- ClamAV (local installation)
- Cloud-based services (AWS, VirusTotal API)
- External service integration
"""

import os
import subprocess
import requests
from typing import Dict, Optional
from flask import current_app
from werkzeug.datastructures import FileStorage
import logging
from contextlib import suppress

logger = logging.getLogger(__name__)


_fail_open_warned = False
_scanner_disabled_logged = False


class FileScanError(RuntimeError):
    """Raised when a file cannot be scanned and fail-open is disabled."""


class FileScanner:
    """File scanner interface for virus/malware detection."""

    @staticmethod
    def _should_fail_open() -> bool:
        """
        Determine whether scanning failures should fail-open.

        Defaults to fail-open only in DEBUG mode.  Production/staging default
        to fail-closed (block upload when scanner errors) unless explicitly
        overridden via FILE_SCANNER_FAIL_OPEN=true.
        """
        cfg = current_app.config
        debug = bool(cfg.get('DEBUG', False))
        explicit = cfg.get('FILE_SCANNER_FAIL_OPEN')
        if explicit is not None:
            fail_open = str(explicit).lower() in ('true', '1', 'yes')
            if fail_open and not debug:
                FileScanner._warn_fail_open_outside_debug()
            return fail_open
        return debug

    @staticmethod
    def _warn_fail_open_outside_debug() -> None:
        """Log (once per process) that uploads are accepted unscanned when the scanner errors."""
        global _fail_open_warned
        if _fail_open_warned:
            return
        _fail_open_warned = True
        logger.critical(
            "FILE_SCANNER_FAIL_OPEN is enabled while DEBUG is off: uploads will be ACCEPTED "
            "UNSCANNED whenever the file scanner is disabled, misconfigured or unreachable. "
            "Unset FILE_SCANNER_FAIL_OPEN (fail-closed) unless this is an accepted risk."
        )

    @staticmethod
    def _allow_disabled_scanner() -> Dict[str, any]:
        """Accept an upload because no malware scanner is configured."""
        global _scanner_disabled_logged
        if not _scanner_disabled_logged:
            _scanner_disabled_logged = True
            logger.info(
                "File scanner is not configured (FILE_SCANNER_TYPE=none); "
                "uploads are accepted without a malware scan."
            )
        return {
            'clean': False,
            'infected': None,
            'threats': [],
            'scanner': 'none',
            'error': 'File scanner disabled',
            'fail_open': True,
        }

    @staticmethod
    def _handle_failure(scanner: str, message: str, fail_open: bool) -> Dict[str, any]:
        """Centralized handler for scanner failures respecting fail-open policy."""
        if fail_open:
            level = logging.WARNING if current_app.config.get('DEBUG', False) else logging.ERROR
            logger.log(level, "File scanner fail-open (%s): %s -- upload proceeds unscanned", scanner, message)
            return {
                'clean': False,
                'infected': None,
                'threats': [],
                'scanner': scanner,
                'error': message,
                'fail_open': True
            }
        raise FileScanError(message)

    @staticmethod
    def _get_file_length(file_storage: FileStorage) -> Optional[int]:
        """Return the size of the uploaded file in bytes, if determinable."""
        length = getattr(file_storage, 'content_length', None)
        if length is not None:
            return length
        stream = getattr(file_storage, 'stream', None)
        if stream and hasattr(stream, 'tell'):
            try:
                current_pos = stream.tell()
                stream.seek(0, os.SEEK_END)
                length = stream.tell()
                stream.seek(current_pos)
                return length
            except Exception as e:
                logger.debug("Could not determine uploaded file length: %s", e, exc_info=True)
                return None
        return None

    @staticmethod
    def scan_file(file_storage: FileStorage) -> Dict[str, any]:
        """
        Scan a file for viruses/malware.

        Args:
            file_storage: FileStorage object to scan

        Returns:
            Dict with scan results:
            {
                'clean': bool,
                'infected': bool,
                'threats': list,
                'scanner': str,
                'error': str or None
            }
        """
        scanner_type = current_app.config.get('FILE_SCANNER_TYPE', 'none').lower()
        fail_open = FileScanner._should_fail_open()

        try:
            if scanner_type == 'none' or not scanner_type:
                # No scanner is configured. Accept the upload. FILE_SCANNER_FAIL_OPEN=false
                # is the explicit opt-in to reject instead.
                explicit = current_app.config.get('FILE_SCANNER_FAIL_OPEN')
                if explicit is not None and str(explicit).lower() not in ('true', '1', 'yes'):
                    return FileScanner._handle_failure('none', 'File scanner disabled', False)
                return FileScanner._allow_disabled_scanner()
            if scanner_type == 'clamav':
                return FileScanner._scan_with_clamav(file_storage, fail_open)
            if scanner_type == 'virustotal':
                return FileScanner._scan_with_virustotal(file_storage, fail_open)
            if scanner_type == 'cloud':
                return FileScanner._scan_with_cloud_service(file_storage, fail_open)

            logger.warning(f"Unknown file scanner type: {scanner_type}")
            return FileScanner._handle_failure('unknown', f'Unknown scanner type: {scanner_type}', fail_open)
        finally:
            try:
                file_storage.stream.seek(0)
            except Exception as e:
                logger.debug("Failed to rewind upload stream after scanning: %s", e, exc_info=True)

    @staticmethod
    def _scan_with_clamav(file_storage: FileStorage, fail_open: bool) -> Dict[str, any]:
        """Scan file using ClamAV (local installation)."""
        try:
            # Save file temporarily for scanning
            import tempfile

            # Create temporary file
            temp_dir = current_app.config.get('TEMP_UPLOAD_DIR', '/tmp')
            os.makedirs(temp_dir, exist_ok=True)

            with tempfile.NamedTemporaryFile(delete=False, dir=temp_dir) as temp_file:
                file_storage.save(temp_file.name)
                temp_path = temp_file.name

            try:
                # Run ClamAV scan
                # Note: Requires 'clamdscan' or 'clamscan' to be installed
                clamdscan_path = current_app.config.get('CLAMAV_SCAN_PATH', 'clamdscan')

                result = subprocess.run(
                    [clamdscan_path, '--no-summary', temp_path],
                    capture_output=True,
                    text=True,
                    timeout=30
                )

                # ClamAV returns 0 if clean, 1 if infected, 2 if error
                if result.returncode == 0:
                    return {
                        'clean': True,
                        'infected': False,
                        'threats': [],
                        'scanner': 'clamav',
                        'error': None,
                        'fail_open': False
                    }
                elif result.returncode == 1:
                    # Extract threat name from output
                    threat = result.stdout.strip().split(':')[1].strip() if ':' in result.stdout else 'Unknown threat'
                    return {
                        'clean': False,
                        'infected': True,
                        'threats': [threat],
                        'scanner': 'clamav',
                        'error': None,
                        'fail_open': False
                    }
                else:
                    logger.error("ClamAV scan error (exit %s): %.500s", result.returncode, result.stderr)
                    return FileScanner._handle_failure('clamav', 'ClamAV scan error', fail_open)

            finally:
                # Clean up temporary file
                if os.path.exists(temp_path):
                    os.unlink(temp_path)

        except FileNotFoundError:
            return FileScanner._handle_failure('clamav', 'ClamAV not installed or not found in PATH', fail_open)
        except subprocess.TimeoutExpired:
            return FileScanner._handle_failure('clamav', 'ClamAV scan timed out', fail_open)
        except Exception as e:
            logger.error(f"ClamAV scan error: {e}")
            return FileScanner._handle_failure('clamav', 'Scan failed.', fail_open)

    @staticmethod
    def _scan_with_virustotal(file_storage: FileStorage, fail_open: bool) -> Dict[str, any]:
        """Scan file using VirusTotal API."""
        try:
            api_key = current_app.config.get('VIRUSTOTAL_API_KEY')
            if not api_key:
                return FileScanner._handle_failure('virustotal', 'VirusTotal API key not configured', fail_open)

            # Upload file to VirusTotal
            url = 'https://www.virustotal.com/vtapi/v2/file/scan'
            files = {'file': (file_storage.filename, file_storage.stream, file_storage.content_type)}
            params = {'apikey': api_key}

            file_storage.stream.seek(0)  # Reset stream position

            response = requests.post(url, files=files, params=params, timeout=30)
            response.raise_for_status()

            scan_data = response.json()

            if scan_data.get('response_code') == 1:
                # Scan submitted successfully, get report
                resource = scan_data.get('resource')

                # Poll for results (in production, use async task)
                report_url = 'https://www.virustotal.com/vtapi/v2/file/report'
                report_response = requests.get(
                    report_url,
                    params={'apikey': api_key, 'resource': resource},
                    timeout=30
                )

                if report_response.status_code == 200:
                    report = report_response.json()
                    positives = report.get('positives', 0)

                    if positives > 0:
                        scans = report.get('scans', {})
                        threats = [name for name, result in scans.items() if result.get('detected')]

                        return {
                            'clean': False,
                            'infected': True,
                            'threats': threats,
                            'scanner': 'virustotal',
                            'error': None,
                            'fail_open': False
                        }
                    else:
                        return {
                            'clean': True,
                            'infected': False,
                            'threats': [],
                            'scanner': 'virustotal',
                            'error': None,
                            'fail_open': False
                        }

            return FileScanner._handle_failure('virustotal', 'VirusTotal API error', fail_open)

        except Exception as e:
            logger.error(f"VirusTotal scan error: {e}")
            return FileScanner._handle_failure('virustotal', 'Scan failed.', fail_open)

    @staticmethod
    def _scan_with_cloud_service(file_storage: FileStorage, fail_open: bool) -> Dict[str, any]:
        """Scan file using cloud-based scanning service."""
        cloud_service_url = current_app.config.get('CLOUD_SCANNER_URL')
        api_key = current_app.config.get('CLOUD_SCANNER_API_KEY')

        if not cloud_service_url or not api_key:
            return FileScanner._handle_failure('cloud', 'Cloud scanner not configured', fail_open)

        max_bytes = current_app.config.get('CLOUD_SCANNER_MAX_BYTES') or current_app.config.get('MAX_CONTENT_LENGTH')
        file_size = FileScanner._get_file_length(file_storage)
        if max_bytes and file_size and file_size > max_bytes:
            return FileScanner._handle_failure(
                'cloud',
                f'File exceeds cloud scanner size limit ({file_size} bytes > {max_bytes} bytes)',
                fail_open
            )

        from app.utils.http.outbound_url import (
            is_local_dev_environment,
            parse_network_allowlist,
            validate_outbound_url,
        )

        # The scanner receives the API key and every uploaded file, so the configured URL
        # is held to the same SSRF policy as any other operator-supplied outbound URL.
        url_check = validate_outbound_url(
            cloud_service_url,
            allow_http=is_local_dev_environment(),
            allowed_networks=parse_network_allowlist(current_app.config.get('CLOUD_SCANNER_ALLOWED_NETWORKS')),
        )
        if not url_check.ok:
            logger.error("CLOUD_SCANNER_URL rejected by outbound policy: %s", url_check.reason)
            return FileScanner._handle_failure('cloud', 'Cloud scanner URL is not permitted', fail_open)

        timeout = current_app.config.get('CLOUD_SCANNER_TIMEOUT', 30)
        auth_header = current_app.config.get('CLOUD_SCANNER_AUTH_HEADER', 'Authorization')
        auth_scheme = current_app.config.get('CLOUD_SCANNER_AUTH_SCHEME', 'Bearer')
        extra_headers = current_app.config.get('CLOUD_SCANNER_EXTRA_HEADERS') or {}

        headers = dict(extra_headers)
        if auth_header:
            headers[auth_header] = f"{auth_scheme} {api_key}".strip() if auth_scheme else api_key

        payload = {
            'filename': file_storage.filename or 'upload.bin',
            'content_type': file_storage.content_type or 'application/octet-stream'
        }

        file_storage.stream.seek(0)
        files = {
            'file': (
                file_storage.filename or 'upload.bin',
                file_storage.stream,
                file_storage.content_type or 'application/octet-stream'
            )
        }

        try:
            response = requests.post(
                cloud_service_url,
                data=payload,
                files=files,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            )
            response.raise_for_status()
        except requests.exceptions.Timeout:
            return FileScanner._handle_failure('cloud', 'Cloud scanner request timed out', fail_open)
        except requests.exceptions.RequestException as exc:
            logger.error(f"Cloud scanner request error: {exc}", exc_info=True)
            return FileScanner._handle_failure('cloud', 'Cloud scanner request failed', fail_open)

        try:
            result = response.json()
        except ValueError:
            return FileScanner._handle_failure('cloud', 'Cloud scanner returned invalid JSON', fail_open)

        clean_flag = result.get('clean')
        infected_flag = result.get('infected')

        if clean_flag is None and infected_flag is None:
            status = (result.get('status') or '').lower()
            if status in ('clean', 'ok'):
                clean_flag = True
                infected_flag = False
            elif status in ('infected', 'dirty', 'malicious'):
                clean_flag = False
                infected_flag = True
            else:
                return FileScanner._handle_failure('cloud', f'Cloud scanner returned unknown status: {status}', fail_open)

        threats = result.get('threats') or []
        if threats and not isinstance(threats, list):
            threats = [str(threats)]

        return {
            'clean': bool(clean_flag) and not bool(infected_flag),
            'infected': bool(infected_flag),
            'threats': threats,
            'scanner': 'cloud',
            'error': None,
            'fail_open': False
        }


def scan_file_for_viruses(file_storage: FileStorage) -> Dict[str, any]:
    """
    Convenience function to scan a file for viruses.

    Args:
        file_storage: FileStorage object to scan

    Returns:
        Dict with scan results

    Raises:
        FileScanError: When scanning fails and fail-open mode is disabled.
    """
    return FileScanner.scan_file(file_storage)


def check_upload_safe(file_storage: FileStorage, *, label: Optional[str] = None) -> Optional[str]:
    """Scan an upload and return a user-facing rejection message, or ``None`` when it may proceed.

    Single entry point for every upload route (AI documents, content management, guidance
    documents, ...). Never raises. With no scanner configured (``FILE_SCANNER_TYPE=none``)
    the upload is accepted unless ``FILE_SCANNER_FAIL_OPEN`` is explicitly false. A configured
    scanner that errors follows the fail-open/fail-closed policy (closed outside DEBUG unless
    ``FILE_SCANNER_FAIL_OPEN`` is explicitly enabled). Infected or indeterminate results are
    rejected. The stream is rewound afterwards.
    """
    name = label or getattr(file_storage, 'filename', None) or 'file'
    try:
        result = scan_file_for_viruses(file_storage)
    except FileScanError as exc:
        logger.warning("Upload '%s' rejected: scanner unavailable or failed closed (%s)", name, exc)
        return "The file could not be scanned for malware, so the upload was rejected. Please try again later."
    except Exception as exc:  # pragma: no cover - defensive: an unexpected scanner bug must not allow the upload
        logger.error("Upload '%s' rejected: unexpected scanner error: %s", name, exc, exc_info=True)
        return "The file could not be scanned for malware, so the upload was rejected."

    if result.get('fail_open'):
        if result.get('scanner') != 'none':
            logger.warning("Upload '%s' accepted unscanned (fail-open): %s", name, result.get('error'))
        return None
    if result.get('infected'):
        threats = ', '.join(str(t) for t in (result.get('threats') or [])) or 'unknown threat'
        logger.warning("Upload '%s' rejected: malware detected (%s)", name, threats)
        return "The file was rejected because it may contain malware."
    if not result.get('clean'):
        logger.warning("Upload '%s' rejected: indeterminate scan result %s", name, result)
        return "The file could not be verified as safe, so the upload was rejected."
    return None


def is_file_clean(file_storage: FileStorage) -> bool:
    """
    Quick check if file is clean (no viruses detected).

    Args:
        file_storage: FileStorage object to check

    Returns:
        True if file is clean, False if infected (raises FileScanError on failure)
    """
    result = FileScanner.scan_file(file_storage)
    return result.get('clean', True)
