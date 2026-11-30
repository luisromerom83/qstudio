# Data definitions de demo para Quadient Cloud (Evolve)

En modo Cloud el asistente no puede crear ni modificar data definitions (el MCP de Quadient Cloud no tiene API para
eso, y Designer solo tiene lectura en `StandardPackage` del ICM de Evolve). Por eso cada vertical tiene un `.jdd`
fijo, generado a partir de `DataBase.json`, la base del tenant: raíz `Clients[]` con `ClientID`. Lo que tenga
`DataBase.json` se conserva tal cual y primero; cada vertical agrega después:

1. **Grupos comunes** (todas): `Customer`, `Address`, `Document`, `Sender`.
2. **Grupos propios de la vertical**:

| Archivo | Vertical | Grupos | Tablas |
|---|---|---|---|
| `Demo General.json` | Cualquier otra (retail, gobierno…) | — | — |
| `Demo Banking.json` | Banca | `Account`, `Loan`, `Card` | `Transactions[]` |
| `Demo Insurance.json` | Seguros | `Policy`, `InsuredObject`, `Claim` | `Coverages[]`, `Beneficiaries[]` |
| `Demo Utilities.json` | Energía / agua / gas | `ServiceAccount`, `Billing`, `Consumption` | `ConsumptionHistory[]`, `Charges[]` |
| `Demo Telecom.json` | Telecom | `Account`, `Plan`, `Billing`, `Device` | `Lines[]`, `Charges[]` |
| `Demo Healthcare.json` | Salud | `Patient`, `HealthPlan`, `Appointment` | `Services[]`, `Prescriptions[]` |

3. **Comodines** (iguales en todas): `Free.Text1…20`, `Free.Number1…10`, `Free.Amount1…10`, `Free.Date1…5`,
   `Free.Flag1…5` y las tablas `Items1[]`, `Items2[]` (`Text1…4`, `Number1…2`, `Amount1…2`, `Date1`).

Cuando el usuario pide un campo que la vertical no tiene, Claude le asigna el siguiente comodín libre del tipo
adecuado y el Studio guarda el mapeo **por template** (p. ej. `montoPrestamo → Free.Amount3`): el formulario muestra
la etiqueta amigable y el JSON usa el comodín.

Los valores llevan su tipo real (números, booleanos, fechas ISO `yyyy-MM-dd`) para que las reglas de visibilidad
puedan comparar (`more`, `less`, `equal`).

## Crear los `.jdd`

1. En Designer: nuevo data definition a partir del JSON de muestra (uno por archivo).
2. Revisar los tipos que la inferencia no detecta:
   - Fechas (`*Date`, `Date`, `PeriodStart/End`, `Free.DateN`, `ItemsN[].Date1`) → **DateTime**, formato `yyyy-MM-dd`.
   - Montos (`Amount*`, `Balance`, `Premium`, `*Payment`, `TotalDue`…) → **Currency** o **Double**.
   - Números enteros que vengan como `x.0` → **Double**; `Free.FlagN` → **Bool**.
3. Opcional: `taskLabel` en los campos que el usuario de Front Office deba capturar.
4. Guardar en ICM bajo `DataDefinitions/<carpeta>/Demo <Vertical>.jdd` y asociar el JSON como datos de muestra.
5. Crear un base template por vertical que use ese `.jdd` y hacer commit (los templates solo ven las variables de
   un base template con commit).

Regenerar los JSON (después de cambiar `DataBase.json` o el generador): `node tools/build-cloud-dd.js`.
