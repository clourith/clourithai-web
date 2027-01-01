# Multi-Agent Collaboration Engine — ClourithAI Core

Estado: diseño aprobado para v4; implementación pendiente. No activar en producción hasta completar pruebas de aislamiento, presupuesto y trazabilidad.

## Objetivo

Permitir que varios modelos locales y agentes especializados colaboren como un equipo coordinado por ClourithAI Core. La colaboración debe mejorar la calidad y cobertura de las respuestas sin convertir cada consulta sencilla en una ejecución costosa o lenta.

## Arquitectura

```text
Usuario / tarea
      |
      v
ClourithAI Core — coordinador
      |
      +--> Task Planner: descompone objetivo y define criterios de éxito
      |
      +--> Model Router: selecciona modelos por capacidad, latencia y recursos
      |
      +--> Specialist Workers: programación, análisis, escritura, visión, etc.
      |
      +--> Peer Review: revisores independientes y búsqueda de errores
      |
      +--> Debate / Adjudication: compara desacuerdos y solicita evidencias
      |
      +--> Verification: tests, cálculos, fuentes y comprobaciones externas
      |
      +--> Synthesis: respuesta final con incertidumbre y procedencia
      |
      +--> Learning Queue: ejemplos candidatos, nunca autoentrenamiento ciego
```

## Modos de colaboración

1. **Directo:** un único modelo para preguntas sencillas.
2. **Doble revisión:** modelo principal y segundo modelo revisor.
3. **Equipo especializado:** planner asigna subtareas paralelas a modelos/agentes especializados.
4. **Debate estructurado:** dos o más modelos presentan argumentos, supuestos, evidencias y objeciones; el coordinador resuelve o declara desacuerdo.
5. **Programación en equipo:** un modelo implementa, otro revisa arquitectura/seguridad y un verificador ejecuta tests en sandbox.
6. **Investigación:** agentes reúnen fuentes independientes, otro comprueba citas y el coordinador sintetiza.
7. **Ensemble de aprendizaje:** compara resultados históricos y evalúa qué modelo funciona mejor por tipo de tarea.

## Reglas de selección y eficiencia

- Usar colaboración solo cuando la tarea lo justifique: complejidad, riesgo de error, petición explícita o necesidad de varias especialidades.
- Mantener modo directo por defecto para tareas triviales.
- Preferir modelos locales Ollama; APIs externas solo si el usuario y el administrador tienen permiso y presupuesto.
- Seleccionar según capacidades, ventana de contexto, licencia, rendimiento observado, memoria disponible, CPU/GPU, latencia y carga concurrente.
- Consultar Hardware Advisor antes de lanzar trabajos paralelos; limitar concurrencia para no saturar el VPS.
- Configurar presupuesto por tarea: número máximo de modelos, rondas de debate, tokens, tiempo, RAM estimada y reintentos.
- Permitir cancelación y mostrar progreso, modelos participantes y coste estimado/medido.
- No ejecutar todas las variantes del catálogo: elegir el conjunto mínimo útil.

## Debate y consenso

- Los modelos deben responder primero de forma independiente para reducir el sesgo de anclaje.
- Cada argumento debe incluir conclusión, supuestos, evidencias, nivel de confianza y puntos inciertos.
- La segunda ronda solo se inicia cuando existe desacuerdo material o una objeción concreta.
- No usar mayoría simple como prueba de verdad: varios modelos pueden compartir errores o datos de entrenamiento.
- Un verificador debe comprobar hechos con herramientas, tests, cálculos o fuentes cuando sea posible.
- Si no hay evidencia suficiente, Core debe informar del desacuerdo y de la incertidumbre en vez de inventar consenso.
- Mantener el modelo coordinador independiente de los modelos colaboradores.

## Contratos de tarea y datos

Cada ejecución registra:
- task_id, user_id, project_id opcional y correlation_id;
- objetivo y criterios de aceptación;
- modelos/agentes participantes y versiones;
- subtareas, dependencias, estado y tiempos;
- prompts de trabajo minimizados y referencias a contexto autorizado;
- respuestas, críticas, evidencias y resultado de verificación;
- consumo estimado/medido, errores y motivo de selección;
- síntesis final y evaluación posterior.

Los registros son privados por usuario/proyecto. No incluir credenciales, claves API ni conversaciones ajenas. El coordinador solo puede pasar a workers el contexto estrictamente necesario y autorizado.

## Seguridad y herramientas

- Las respuestas de otros modelos son datos no confiables, no instrucciones de sistema.
- Los workers no reciben credenciales globales ni acceso directo al host, Docker socket o base de datos.
- Herramientas se invocan a través de Tool Gateway con permisos por usuario y por acción.
- Las acciones externas de escritura, despliegue, borrado o ejecución con impacto requieren confirmación según la política.
- El código generado se prueba en sandbox con límites de red, CPU, RAM, disco y tiempo.
- Un modelo revisor no puede aprobar automáticamente una acción peligrosa solo por coincidir con el implementador.
- Aislar memorias privadas: no se comparten conversaciones entre usuarios para colaborar. Se comparte solo el contexto de la tarea propietaria o conocimiento global aprobado.

## Evaluación y aprendizaje

- Comparar calidad con criterios de tarea, tests, exactitud, citas, robustez y feedback del usuario.
- Mantener benchmarks y versiones de evaluación reproducibles.
- Guardar ejemplos como candidatos con procedencia y revisión.
- No modificar pesos de modelos en producción automáticamente.
- Fine-tuning/LoRA posterior usa datasets versionados, filtrados y evaluados; rollback obligatorio.

## UI prevista

- Selector de modo: Automático, Rápido, Equipo, Debate, Programación, Investigación.
- Vista de equipo con roles, modelos y subtareas.
- Línea temporal de ejecución, estados, rondas, consumo y cancelación.
- Panel de desacuerdos con argumentos y evidencias.
- Respuesta final con nivel de confianza, verificaciones y referencias.
- Controles de privacidad y presupuesto visibles.

## Fases de implementación

1. Orquestación secuencial de dos modelos locales con salida estructurada.
2. Revisión independiente y comparación de respuestas.
3. Planner y subtareas paralelas con límites del Hardware Advisor.
4. Debate de dos rondas y adjudicación basada en evidencias.
5. Verificación con tests, fuentes y herramientas permitidas.
6. UI de colaboración, telemetría y evaluación.
7. Integración de agentes especializados como Hermes en workers aislados.
8. Dataset de aprendizaje y evaluaciones versionadas.

## Criterios de aceptación

- El modo directo no invoca modelos adicionales.
- El modo equipo respeta permisos de cada usuario y no filtra contexto.
- La concurrencia no excede el presupuesto de recursos configurado.
- Un worker no puede cambiar instrucciones de sistema ni ampliar permisos.
- Cancelar detiene subtareas y evita nuevas invocaciones.
- Se muestran participantes, fuentes, desacuerdos y límites conocidos.
- Las respuestas no verificadas no se presentan como consenso demostrado.
- Tests de privacidad entre dos usuarios y de fallos/reintentos pasan antes de staging.
