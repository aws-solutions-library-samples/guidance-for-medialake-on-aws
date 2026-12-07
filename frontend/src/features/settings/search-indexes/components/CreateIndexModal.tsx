/**
 * CreateIndexModal
 *
 * Modal dialog for creating a new search index (keyword or vector).
 * Provides form fields that adapt based on the selected index type,
 * with validation matching backend Pydantic model constraints.
 */

import { useState, useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  Dialog,
  Button,
  Select,
  SelectItem,
  Input,
  TextArea,
} from '@/shared/components/ui/primitives';
import { toast } from '@/shared/components/ui/primitives';
import { useCreateSearchIndex } from '../api';
import type {
  IndexType,
  StorageBackend,
  SimilarityMetric,
  Modality,
  AnalyzerType,
  CreateSearchIndexInput,
} from '../types';

// Props

export interface CreateIndexModalProps {
  isOpen: boolean;
  onClose: () => void;
}

// Option data

interface SelectOption {
  id: string;
  label: string;
}

// Validation helpers

interface ValidationErrors {
  name?: string;
  schemaId?: string;
  dimensions?: string;
  similarityMetric?: string;
  modality?: string;
}

function validate(
  indexType: IndexType | '',
  name: string,
  schemaId: string,
  dimensions: string,
  similarityMetric: SimilarityMetric | '',
  modality: Modality | '',
  t: (key: string) => string
): ValidationErrors {
  const errors: ValidationErrors = {};

  if (name.length < 3 || name.length > 200) {
    errors.name = t('common:VALIDATION.REQUIRED');
  }

  if (indexType === 'keyword' && !schemaId) {
    errors.schemaId = t('common:VALIDATION.REQUIRED');
  }

  if (indexType === 'vector') {
    const dim = Number(dimensions);
    if (!dimensions || isNaN(dim) || dim < 1 || dim > 4096 || !Number.isInteger(dim)) {
      errors.dimensions = t('INDEXES.FORM.DIMENSIONS_HELP');
    }
    if (!similarityMetric) {
      errors.similarityMetric = t('common:VALIDATION.REQUIRED');
    }
    if (!modality) {
      errors.modality = t('common:VALIDATION.REQUIRED');
    }
  }

  return errors;
}

// Component

export function CreateIndexModal({ isOpen, onClose }: CreateIndexModalProps) {
  const { t } = useI18n('settings');
  const createIndex = useCreateSearchIndex();

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [indexType, setIndexType] = useState<IndexType | ''>('');
  const [storageBackend, setStorageBackend] = useState<StorageBackend | ''>('');

  // Keyword fields
  const [schemaId, setSchemaId] = useState('');
  const [analyzerType, setAnalyzerType] = useState<AnalyzerType | ''>('');

  // Vector fields
  const [dimensions, setDimensions] = useState('');
  const [similarityMetric, setSimilarityMetric] = useState<SimilarityMetric | ''>('');
  const [modality, setModality] = useState<Modality | ''>('');
  const [modelId, setModelId] = useState('');
  const [modelVersion, setModelVersion] = useState('');

  const [errors, setErrors] = useState<ValidationErrors>({});

  const indexTypeOptions: SelectOption[] = useMemo(
    () => [
      { id: 'keyword', label: t('INDEXES.TYPE.KEYWORD') },
      { id: 'vector', label: t('INDEXES.TYPE.VECTOR') },
    ],
    [t]
  );

  const storageOptions: SelectOption[] = useMemo(
    () => [
      { id: 'opensearch', label: t('INDEXES.STORAGE.OPENSEARCH') },
      { id: 's3_vector', label: t('INDEXES.STORAGE.S3_VECTOR') },
    ],
    [t]
  );

  const metricOptions: SelectOption[] = useMemo(
    () => [
      { id: 'l2', label: t('INDEXES.METRIC.L2') },
      { id: 'cosine', label: t('INDEXES.METRIC.COSINE') },
      { id: 'euclidean', label: t('INDEXES.METRIC.EUCLIDEAN') },
    ],
    [t]
  );

  const modalityOptions: SelectOption[] = useMemo(
    () => [
      { id: 'video', label: t('INDEXES.MODALITY.VIDEO') },
      { id: 'image', label: t('INDEXES.MODALITY.IMAGE') },
      { id: 'audio', label: t('INDEXES.MODALITY.AUDIO') },
      { id: 'text', label: t('INDEXES.MODALITY.TEXT') },
    ],
    [t]
  );

  const analyzerOptions: SelectOption[] = useMemo(
    () => [
      { id: 'standard', label: 'Standard' },
      { id: 'custom', label: 'Custom' },
    ],
    []
  );

  const resetForm = useCallback(() => {
    setName('');
    setDescription('');
    setIndexType('');
    setStorageBackend('');
    setSchemaId('');
    setAnalyzerType('');
    setDimensions('');
    setSimilarityMetric('');
    setModality('');
    setModelId('');
    setModelVersion('');
    setErrors({});
  }, []);

  const handleClose = useCallback(() => {
    resetForm();
    onClose();
  }, [resetForm, onClose]);

  const handleSubmit = useCallback(() => {
    if (!indexType) return;

    const validationErrors = validate(
      indexType,
      name,
      schemaId,
      dimensions,
      similarityMetric,
      modality,
      t
    );

    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors);
      return;
    }

    setErrors({});

    const input: CreateSearchIndexInput = {
      name,
      description: description || undefined,
      indexType: indexType as IndexType,
      storageBackend: (storageBackend || 'opensearch') as StorageBackend,
    };

    if (indexType === 'keyword') {
      input.keywordConfig = {
        schemaId,
        ...(analyzerType ? { analyzerType: analyzerType as AnalyzerType } : {}),
      };
    }

    if (indexType === 'vector') {
      input.vectorConfig = {
        dimensions: Number(dimensions),
        similarityMetric: similarityMetric as SimilarityMetric,
        modality: modality as Modality,
        ...(modelId ? { modelId } : {}),
        ...(modelVersion ? { modelVersion } : {}),
      };
    }

    createIndex.mutate(input, {
      onSuccess: () => {
        toast.success(t('INDEXES.TOAST.CREATE_SUCCESS'));
        handleClose();
      },
      onError: () => {
        toast.error(t('INDEXES.ERRORS.CREATE_FAILED'));
      },
    });
  }, [
    indexType,
    name,
    description,
    storageBackend,
    schemaId,
    analyzerType,
    dimensions,
    similarityMetric,
    modality,
    modelId,
    modelVersion,
    t,
    createIndex,
    handleClose,
  ]);

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('INDEXES.CREATE')}</h2>

      <div className="mt-4 space-y-4">
        {/* Name */}
        <Input
          label={t('INDEXES.FORM.NAME')}
          placeholder={t('INDEXES.FORM.NAME_PLACEHOLDER')}
          value={name}
          onChange={setName}
          isInvalid={!!errors.name}
        />
        {errors.name && <p className="text-xs text-danger -mt-3">{errors.name}</p>}

        {/* Description */}
        <TextArea
          label={t('INDEXES.FORM.DESCRIPTION')}
          placeholder={t('INDEXES.FORM.DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
          rows={2}
        />

        {/* Index Type */}
        <Select
          label={t('INDEXES.FORM.INDEX_TYPE')}
          items={indexTypeOptions}
          selectedKey={indexType || null}
          onSelectionChange={(key) => {
            setIndexType(key as IndexType);
            setErrors({});
          }}
          placeholder={t('INDEXES.FORM.SELECT_TYPE')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        {/* Storage Backend */}
        <Select
          label={t('INDEXES.FORM.STORAGE_BACKEND')}
          items={storageOptions}
          selectedKey={storageBackend || null}
          onSelectionChange={(key) => setStorageBackend(key as StorageBackend)}
          placeholder={t('INDEXES.FORM.SELECT_STORAGE')}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>

        {/* Keyword-specific fields */}
        {indexType === 'keyword' && (
          <div className="space-y-4 pt-2">
            <p className="text-sm font-medium text-[var(--color-text)]">
              {t('INDEXES.FORM.KEYWORD_CONFIG')}
            </p>
            <Input
              label={t('INDEXES.FORM.SCHEMA')}
              placeholder={t('INDEXES.FORM.SCHEMA_PLACEHOLDER')}
              value={schemaId}
              onChange={setSchemaId}
              isInvalid={!!errors.schemaId}
            />
            {errors.schemaId && <p className="text-xs text-danger -mt-3">{errors.schemaId}</p>}
            <Select
              label={t('INDEXES.FORM.ANALYZER_TYPE')}
              items={analyzerOptions}
              selectedKey={analyzerType || null}
              onSelectionChange={(key) => setAnalyzerType(key as AnalyzerType)}
              placeholder={t('INDEXES.FORM.SELECT_ANALYZER')}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
          </div>
        )}

        {/* Vector-specific fields */}
        {indexType === 'vector' && (
          <div className="space-y-4 pt-2">
            <p className="text-sm font-medium text-[var(--color-text)]">
              {t('INDEXES.FORM.VECTOR_CONFIG')}
            </p>
            <Input
              label={t('INDEXES.FORM.DIMENSIONS')}
              placeholder={t('INDEXES.FORM.DIMENSIONS_PLACEHOLDER')}
              value={dimensions}
              onChange={setDimensions}
              type="number"
              isInvalid={!!errors.dimensions}
            />
            {errors.dimensions && <p className="text-xs text-danger -mt-3">{errors.dimensions}</p>}

            <Select
              label={t('INDEXES.FORM.SIMILARITY_METRIC')}
              items={metricOptions}
              selectedKey={similarityMetric || null}
              onSelectionChange={(key) => setSimilarityMetric(key as SimilarityMetric)}
              placeholder={t('INDEXES.FORM.SELECT_METRIC')}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {errors.similarityMetric && (
              <p className="text-xs text-danger">{errors.similarityMetric}</p>
            )}

            <Select
              label={t('INDEXES.FORM.MODALITY')}
              items={modalityOptions}
              selectedKey={modality || null}
              onSelectionChange={(key) => setModality(key as Modality)}
              placeholder={t('INDEXES.FORM.SELECT_MODALITY')}
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>
            {errors.modality && <p className="text-xs text-danger">{errors.modality}</p>}

            {/* Optional model info */}
            <Input
              label={t('INDEXES.FORM.MODEL_ID')}
              placeholder={t('INDEXES.FORM.MODEL_ID_PLACEHOLDER')}
              value={modelId}
              onChange={setModelId}
            />
            <Input
              label={t('INDEXES.FORM.MODEL_VERSION')}
              placeholder={t('INDEXES.FORM.MODEL_VERSION_PLACEHOLDER')}
              value={modelVersion}
              onChange={setModelVersion}
            />
          </div>
        )}
      </div>

      {/* Actions */}
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSubmit}
          isDisabled={!indexType || !name || createIndex.isPending}
        >
          {createIndex.isPending ? t('common:ACTIONS.SAVE') : t('INDEXES.CREATE')}
        </Button>
      </div>
    </Dialog>
  );
}
